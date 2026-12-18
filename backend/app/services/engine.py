from __future__ import annotations

import json
import random
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN

from sqlalchemy import cast, delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.types import Float
from sqlalchemy.orm import Session

from ..models import AccountSnapshot, Candle, Instrument, Order, Position, TradeNote, TrainingSession
from .market_data import TIMEFRAME_MINUTES, read_candles
from .trading_math import ZERO, dec, equity as _equity, execution_price as _execution_price, liquidation_required as _liquidation_required, money, risk_per_unit as _risk_per_unit


MIN_REQUIRED_CANDLES = {"1m": 240, "5m": 240, "15m": 240, "1h": 240, "4h": 60, "1d": 3}
MAX_TRAINING_STEPS = 1000
DEFAULT_TRAINING_WINDOW = 1200
RANDOM_LOOKBACK = 200
BLIND_CHART_EPOCH = 946684800  # 2000-01-01 00:00 UTC; keeps blind charts date-free.


def warmup_size_for_count(count: int) -> int:
    return min(200, max(3, count // 3))


def preferred_data_source(db: Session, symbol: str, timeframe: str) -> str:
    """Pick a source that actually exists for the requested timeframe.

    Higher timeframes rebuilt from the canonical 1m store intentionally use
    ``derived-from-1m`` as their provenance. Treating the 1m source name as
    universal made those valid bars invisible to the training engine.
    """
    candidates = ["dukascopy-xauusd-bid", "csv"] if symbol == "XAUUSD" else ["binance-futures"]
    if timeframe != "1m":
        candidates.append("derived-from-1m")

    counts: dict[str, int] = {}
    for source in candidates:
        counts[source] = int(db.scalar(select(func.count(Candle.id)).where(
            Candle.symbol == symbol,
            Candle.timeframe == timeframe,
            Candle.source == source,
        )) or 0)
        if counts[source] >= MIN_REQUIRED_CANDLES[timeframe]:
            return source
    # Preserve a useful error message in create_session when every candidate
    # is undersized, while preferring the source with the most usable rows.
    return max(candidates, key=lambda source: counts[source])


def random_training_start_time(db: Session, symbol: str, timeframe: str, source: str | None = None, exclude_year: int | None = None) -> datetime | None:
    """Choose a historical start uniformly while leaving room for a full run.

    ``create_session`` keeps a 200-candle lookback before the requested start,
    so return the timestamp at ``actual_start + RANDOM_LOOKBACK``.
    """
    selected_source = source or preferred_data_source(db, symbol, timeframe)
    row_count = db.scalar(select(func.count(Candle.id)).where(Candle.symbol == symbol, Candle.timeframe == timeframe, Candle.source == selected_source)) or 0
    warmup = warmup_size_for_count(row_count)
    latest_actual_start = row_count - warmup - MAX_TRAINING_STEPS - 1
    if latest_actual_start < 0:
        return None
    first_row = read_candles(db, symbol, timeframe, limit=1, source=selected_source)
    last_valid_row = read_candles(db, symbol, timeframe, limit=1, offset=latest_actual_start, source=selected_source)
    if not first_row or not last_valid_row:
        return None
    first_time = first_row[0].timestamp_utc
    last_valid_time = last_valid_row[0].timestamp_utc

    def year_buckets(excluded: int | None) -> list[tuple[int, int, int]]:
        buckets: list[tuple[int, int, int]] = []
        for year in range(first_time.year, last_valid_time.year + 1):
            if year == excluded:
                continue
            year_start = datetime(year, 1, 1)
            year_end = datetime(year + 1, 1, 1)
            upper_bound = min(last_valid_time, year_end - timedelta(microseconds=1))
            if upper_bound < year_start:
                continue
            before_count = db.scalar(select(func.count(Candle.id)).where(Candle.symbol == symbol, Candle.timeframe == timeframe, Candle.source == selected_source, Candle.timestamp_utc < year_start)) or 0
            year_count = db.scalar(select(func.count(Candle.id)).where(Candle.symbol == symbol, Candle.timeframe == timeframe, Candle.source == selected_source, Candle.timestamp_utc >= year_start, Candle.timestamp_utc <= upper_bound)) or 0
            if year_count:
                buckets.append((year, int(before_count), int(year_count)))
        return buckets

    buckets = year_buckets(exclude_year)
    if not buckets and exclude_year is not None:
        buckets = year_buckets(None)
    if not buckets:
        return None
    _, bucket_start, bucket_count = random.choice(buckets)
    actual_start = bucket_start + random.randint(0, bucket_count - 1)
    anchor = read_candles(db, symbol, timeframe, limit=1, offset=min(row_count - 1, actual_start + RANDOM_LOOKBACK), source=selected_source)
    return anchor[0].timestamp_utc if anchor else None


def _idempotency_key(note: str | None) -> str | None:
    if not note:
        return None
    if note.startswith("idempotency:"):
        return note.removeprefix("idempotency:")
    try:
        value = json.loads(note)
        return value.get("idempotency_key") if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


def _existing_idempotent_order(db: Session, session: TrainingSession, key: str | None) -> Order | None:
    if not key:
        return None
    direct = db.scalar(select(Order).where(Order.session_id == session.id, Order.idempotency_key == key).limit(1))
    if direct:
        return direct
    # Keep old sessions safe while they are migrated from the historical note
    # encoding. New orders use the dedicated indexed column below.
    orders = db.scalars(select(Order).where(Order.session_id == session.id).order_by(Order.id)).all()
    return next((order for order in orders if _idempotency_key(order.note) == key), None)


def candle_out(row: Candle, session: TrainingSession | None = None) -> dict:
    stamp = row.timestamp_utc.replace(tzinfo=timezone.utc)
    if session and session.hidden_date and session.status != "completed" and session.market_start_utc:
        start = session.market_start_utc.replace(tzinfo=timezone.utc)
        chart_time = BLIND_CHART_EPOCH + max(0, int((stamp - start).total_seconds()))
    else:
        chart_time = int(stamp.timestamp())
    return {"time": chart_time, "open": float(row.open), "high": float(row.high), "low": float(row.low), "close": float(row.close), "volume": float(row.volume)}


def create_session(db: Session, payload) -> TrainingSession:
    preferred_source = preferred_data_source(db, payload.symbol, payload.timeframe)
    base_filter = (Candle.symbol == payload.symbol, Candle.timeframe == payload.timeframe, Candle.source == preferred_source)
    row_count = db.scalar(select(func.count(Candle.id)).where(*base_filter)) or 0
    if row_count < MIN_REQUIRED_CANDLES[payload.timeframe]:
        raise ValueError(f"{payload.symbol} 的真实 {preferred_source} 数据不足 {MIN_REQUIRED_CANDLES[payload.timeframe]} 根 {payload.timeframe} K 线，请先在数据管理中同步/导入后再训练")
    start_index = max(0, row_count - DEFAULT_TRAINING_WINDOW)
    if payload.start_time:
        requested_start = payload.start_time.replace(tzinfo=None)
        before_count = db.scalar(select(func.count(Candle.id)).where(*base_filter, Candle.timestamp_utc < requested_start)) or 0
        start_index = max(0, min(row_count - 1, before_count) - 200)
    session_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    warmup = warmup_size_for_count(row_count)
    start_row = read_candles(db, payload.symbol, payload.timeframe, limit=1, offset=start_index, source=preferred_source)[0]
    cursor_row = read_candles(db, payload.symbol, payload.timeframe, limit=1, offset=start_index + warmup - 1, source=preferred_source)[0]
    observed_until = cursor_row.timestamp_utc + timedelta(minutes=TIMEFRAME_MINUTES[payload.timeframe])
    session = TrainingSession(id=session_id, symbol=payload.symbol, timeframe=payload.timeframe, data_source=preferred_source, mode=payload.mode, status="running", started_at=now, updated_at=now, cursor=warmup, initial_equity=payload.initial_equity, cash=payload.initial_equity, max_steps=MAX_TRAINING_STEPS, hidden_symbol=int(payload.hide_symbol or payload.mode == "blind"), hidden_date=int(payload.hide_date or payload.mode == "blind"), seed=start_index, training_start_utc=start_row.timestamp_utc, training_cursor_utc=cursor_row.timestamp_utc, market_start_utc=start_row.timestamp_utc, market_cursor_utc=cursor_row.timestamp_utc, observed_until_utc=observed_until)
    db.add(session)
    db.add(Position(session_id=session_id, quantity="0", avg_price="0", leverage=payload.leverage or 10))
    db.add(AccountSnapshot(session_id=session_id, cursor=warmup, equity=payload.initial_equity, cash=payload.initial_equity, timestamp_utc=now))
    db.commit()
    return session


def _base_rows(db: Session, session: TrainingSession) -> list[Candle]:
    return read_candles(db, session.symbol, session.timeframe, source=session.data_source if session.data_source != "mixed" else None)


def _rows_slice(db: Session, session: TrainingSession, offset: int, limit: int) -> list[Candle]:
    return read_candles(db, session.symbol, session.timeframe, limit=limit, offset=offset, source=session.data_source if session.data_source != "mixed" else None)


def _row_at(db: Session, session: TrainingSession, offset: int) -> Candle | None:
    return next(iter(_rows_slice(db, session, offset, 1)), None)


def _source_filter(session: TrainingSession):
    return Candle.source == session.data_source if session.data_source != "mixed" else None


def _first_at_or_after(db: Session, session: TrainingSession, timeframe: str, stamp: datetime) -> Candle | None:
    query = select(Candle).where(Candle.symbol == session.symbol, Candle.timeframe == timeframe, Candle.timestamp_utc >= stamp).order_by(Candle.timestamp_utc.asc()).limit(1)
    source = _source_filter(session)
    if source is not None:
        query = query.where(source)
    return db.scalar(query)


def _last_at_or_before(db: Session, session: TrainingSession, timeframe: str, stamp: datetime) -> Candle | None:
    query = select(Candle).where(Candle.symbol == session.symbol, Candle.timeframe == timeframe, Candle.timestamp_utc <= stamp).order_by(Candle.timestamp_utc.desc()).limit(1)
    source = _source_filter(session)
    if source is not None:
        query = query.where(source)
    return db.scalar(query)


def _ensure_market_times(db: Session, session: TrainingSession) -> None:
    if session.market_start_utc and session.market_cursor_utc:
        if not session.training_start_utc:
            session.training_start_utc = session.market_start_utc
        if not session.training_cursor_utc:
            session.training_cursor_utc = session.market_cursor_utc
        if not session.observed_until_utc:
            session.observed_until_utc = session.market_cursor_utc + timedelta(minutes=TIMEFRAME_MINUTES[session.timeframe])
        return
    start_row = _row_at(db, session, max(0, session.seed))
    cursor_row = _row_at(db, session, max(0, session.seed + max(session.cursor - 1, 0)))
    if start_row:
        session.training_start_utc = session.training_start_utc or start_row.timestamp_utc
        session.market_start_utc = start_row.timestamp_utc
    if cursor_row:
        session.training_cursor_utc = session.training_cursor_utc or cursor_row.timestamp_utc
        session.market_cursor_utc = cursor_row.timestamp_utc
        session.observed_until_utc = session.observed_until_utc or (cursor_row.timestamp_utc + timedelta(minutes=TIMEFRAME_MINUTES[session.timeframe]))


MAX_VISIBLE_CANDLES = 5000


def _visible_payload(db: Session, session: TrainingSession, full: bool = False) -> tuple[list[dict], Decimal]:
    """Read the visible chart range using scalar columns instead of ORM rows.

    A 4h -> 1m switch can contain tens of thousands of candles.  Materializing
    every Candle model and then walking it a second time for JSON was the main
    source of the several-second pause.  This path selects only the seven
    response columns and builds the chart dictionaries in one pass.

    Every response is capped at MAX_VISIBLE_CANDLES (most recent bars). Trade
    review has a dedicated padded snapshot endpoint, so completion must not
    turn a normal response into an unbounded export of unseen future history.
    """
    _ensure_market_times(db, session)
    if not session.market_start_utc or not session.market_cursor_utc:
        return [], ZERO
    query = select(Candle.timestamp_utc, Candle.open, Candle.high, Candle.low, Candle.close, Candle.volume).where(
        Candle.symbol == session.symbol,
        Candle.timeframe == session.timeframe,
        Candle.timestamp_utc >= session.market_start_utc,
        Candle.timestamp_utc <= session.market_cursor_utc,
    ).order_by(Candle.timestamp_utc.desc()).limit(MAX_VISIBLE_CANDLES)
    source = _source_filter(session)
    if source is not None:
        query = query.where(source)
    rows = list(reversed(db.execute(query).all()))
    output: list[dict] = []
    last_price = ZERO
    for row in rows:
        stamp, open_price, high, low, close, volume = row
        last_price = dec(close)
        if session.hidden_date and session.status != "completed" and session.market_start_utc:
            chart_time = BLIND_CHART_EPOCH + max(0, int((stamp.replace(tzinfo=timezone.utc) - session.market_start_utc.replace(tzinfo=timezone.utc)).total_seconds()))
        else:
            chart_time = int(stamp.replace(tzinfo=timezone.utc).timestamp())
        output.append({
            "time": chart_time,
            "open": float(open_price),
            "high": float(high),
            "low": float(low),
            "close": float(close),
            "volume": float(volume),
        })
    return output, last_price


def _lower_rows(db: Session, session: TrainingSession, start: datetime, end: datetime) -> list[Candle]:
    return read_candles(db, session.symbol, "1m", start=start, end=end, source=session.data_source if session.data_source != "mixed" else None)


def _instrument(db: Session, session: TrainingSession) -> Instrument:
    item = db.get(Instrument, session.symbol)
    if not item:
        raise ValueError("未知品种")
    return item


def _mark_price(db: Session, session: TrainingSession) -> Decimal:
    _ensure_market_times(db, session)
    row = _last_at_or_before(db, session, session.timeframe, session.market_cursor_utc) if session.market_cursor_utc else None
    return dec(row.close) if row else ZERO


def _next_1m_bar(db: Session, session: TrainingSession) -> Candle | None:
    """First executable 1m candle after the fully observed current bar.

    Market orders should fill at the next available print rather than the
    close of a bar the trader has already fully observed. A higher-timeframe
    cursor is the *opening* timestamp of that bar, so ``cursor + 1 minute`` is
    still inside already-visible OHLC. Advance by the full timeframe width.
    """
    _ensure_market_times(db, session)
    if not session.market_cursor_utc:
        return None
    executable_from = session.observed_until_utc or (session.market_cursor_utc + timedelta(minutes=TIMEFRAME_MINUTES[session.timeframe]))
    return _first_at_or_after(db, session, "1m", executable_from)


def _snapshot(db: Session, session: TrainingSession, position: Position, price: Decimal) -> None:
    item = _instrument(db, session)
    equity = _equity(session, position, price, item)
    # Running peak via SQL MAX on numeric cast (equity is stored as text).
    prior_peak = db.scalar(select(func.max(cast(AccountSnapshot.equity, Float))).where(AccountSnapshot.session_id == session.id))
    peak = max(equity, dec(prior_peak) if prior_peak is not None else ZERO)
    drawdown = (equity - peak) / peak * Decimal("100") if peak else ZERO
    db.add(AccountSnapshot(session_id=session.id, cursor=session.cursor, equity=money(equity), cash=money(dec(session.cash)), drawdown=money(drawdown), timestamp_utc=datetime.now(timezone.utc).replace(tzinfo=None)))


def _entry_fees_for_position(db: Session, session: TrainingSession) -> Decimal:
    last_close_id = db.scalar(select(func.max(Order.id)).where(Order.session_id == session.id, Order.side == "close")) or 0
    opening_orders = db.scalars(select(Order).where(Order.session_id == session.id, Order.id > last_close_id, Order.side.in_(["long", "short"]))).all()
    return sum((dec(order.fee) for order in opening_orders), ZERO)


def _close_position(db: Session, session: TrainingSession, position: Position | None, item: Instrument, price: Decimal, reason: str = "手动平仓", market_time_utc: datetime | None = None, idempotency_key: str | None = None) -> dict | None:
    if not position:
        return None
    quantity = dec(position.quantity)
    if quantity <= ZERO or not position.side:
        return None
    fill = _execution_price(item, price, "short" if position.side == "long" else "long")
    gross_pnl = (fill - dec(position.avg_price)) * quantity * dec(item.contract_size) if position.side == "long" else (dec(position.avg_price) - fill) * quantity * dec(item.contract_size)
    close_fee = abs(fill * quantity * dec(item.taker_fee_rate) * dec(item.contract_size))
    entry_fee = _entry_fees_for_position(db, session)
    net_pnl = gross_pnl - entry_fee - close_fee
    session.cash = money(dec(session.cash) + gross_pnl - close_fee)
    session.realized_pnl = money(dec(session.realized_pnl) + net_pnl)
    note_data = {"reason": reason, "pnl": money(net_pnl), "gross_pnl": money(gross_pnl), "entry_fee": money(entry_fee), "close_fee": money(close_fee), "net_pnl": money(net_pnl)}
    if idempotency_key:
        note_data["idempotency_key"] = idempotency_key
    order = Order(session_id=session.id, side="close", quantity=str(quantity), order_type="market", status="filled", created_at=datetime.now(timezone.utc).replace(tzinfo=None), market_time_utc=market_time_utc or session.training_cursor_utc or session.market_cursor_utc, fill_price=str(fill), fee=money(close_fee), idempotency_key=idempotency_key, note=json.dumps(note_data, ensure_ascii=False))
    db.add(order)
    position.side, position.quantity, position.avg_price, position.stop_loss, position.take_profit, position.unrealized_pnl = None, "0", "0", None, None, "0"
    return {"price": float(fill), "pnl": float(net_pnl), "gross_pnl": float(gross_pnl), "fee": float(entry_fee + close_fee), "reason": reason}


def _check_stops(db: Session, session: TrainingSession, position: Position, item: Instrument, lower: list[Candle]) -> list[dict]:
    events = []
    if not position.side or dec(position.quantity) <= ZERO:
        return events
    stop, target = dec(position.stop_loss), dec(position.take_profit)
    for row in lower:
        high, low = dec(row.high), dec(row.low)
        stop_hit = (position.side == "long" and stop > ZERO and low <= stop) or (position.side == "short" and stop > ZERO and high >= stop)
        target_hit = (position.side == "long" and target > ZERO and high >= target) or (position.side == "short" and target > ZERO and low <= target)
        if stop_hit or target_hit:
            # Conservative: stop is evaluated first if both are hit.
            reason = "止损触发" if stop_hit else "止盈触发"
            if stop_hit:
                # Gap-through fill — if the bar opens beyond the stop,
                # fill at the open (worse), then adverse execution applies.
                bar_open = dec(row.open)
                fill_ref = min(bar_open, stop) if position.side == "long" else max(bar_open, stop)
            else:
                # Limit-style TP: fill at the target price (standard for resting
                # take-profit). Do not gift a gap-through better than the limit.
                fill_ref = target
            close = _close_position(db, session, position, item, fill_ref, reason, row.timestamp_utc)
            if close:
                events.append(close)
            break
        liquidation_price = low if position.side == "long" else high
        if _liquidation_required(session, position, item, liquidation_price):
            close = _close_position(db, session, position, item, liquidation_price, "强制平仓", row.timestamp_utc)
            if close:
                events.append(close)
            break
    return events


def _finish_session_at_mark(db: Session, session: TrainingSession, reason: str) -> None:
    position = db.get(Position, session.id)
    if position and position.side:
        item = _instrument(db, session)
        price = _mark_price(db, session)
        _close_position(db, session, position, item, price, reason)
        _snapshot(db, session, position, price)
    session.status = "completed"
    session.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)


def advance(db: Session, session: TrainingSession, expected_cursor: int | None = None) -> dict:
    if session.status not in {"running", "paused"}:
        raise ValueError("训练已结束，不能继续推进")
    if expected_cursor is not None and expected_cursor != session.cursor:
        raise ValueError(f"客户端游标不一致：期望 {expected_cursor}，当前 {session.cursor}，请刷新后重试")
    _ensure_market_times(db, session)
    if not session.market_cursor_utc:
        raise ValueError("当前训练位置无对应行情")
    observed_until = session.observed_until_utc or (session.market_cursor_utc + timedelta(minutes=TIMEFRAME_MINUTES[session.timeframe]))
    upcoming = _first_at_or_after(db, session, session.timeframe, session.market_cursor_utc + timedelta(microseconds=1))
    position = db.get(Position, session.id)
    if upcoming is None:
        _finish_session_at_mark(db, session, "行情结束自动平仓")
        db.commit()
        return session_payload(db, session)
    end = upcoming.timestamp_utc + timedelta(minutes=TIMEFRAME_MINUTES[session.timeframe] - 1)
    # A coarse-timeframe switch can place the next bar partly inside history
    # that was already observed on a finer timeframe. Only evaluate the still
    # unseen portion after the absolute observation horizon.
    lower_start = max(upcoming.timestamp_utc, observed_until)
    lower = _lower_rows(db, session, lower_start, end) if lower_start <= end else []
    item = _instrument(db, session)
    if position:
        # When 1m data is missing inside the parent bar, still evaluate SL/TP
        # (and liquidation) against the parent OHLC so a gap-through stop is
        # never silently skipped.
        stop_rows = lower if lower else [upcoming]
        _check_stops(db, session, position, item, stop_rows)
        # C3: after stop/target checks, still verify liquidation against the
        # parent bar.  1m gaps (empty lower rows) previously skipped this
        # entirely, leaving positions alive past their maintenance margin.
        if position.side and dec(position.quantity) > ZERO:
            if _liquidation_required(session, position, item, dec(upcoming.close)):
                _close_position(db, session, position, item, dec(upcoming.close), "强制平仓", upcoming.timestamp_utc)
            elif not lower:
                # No 1m data available – fall back to the parent bar extremes.
                worst = dec(upcoming.low) if position.side == "long" else dec(upcoming.high)
                if _liquidation_required(session, position, item, worst):
                    _close_position(db, session, position, item, worst, "强制平仓", upcoming.timestamp_utc)
    # CAS: refuse if another request already advanced this cursor.
    result = db.execute(
        text("UPDATE training_sessions SET cursor = cursor + 1 WHERE id = :id AND cursor = :expected"),
        {"id": session.id, "expected": session.cursor},
    )
    if result.rowcount != 1:
        db.rollback()
        raise ValueError("客户端游标不一致：训练已被并发推进，请刷新后重试")
    session.cursor += 1
    session.training_cursor_utc = upcoming.timestamp_utc
    session.market_cursor_utc = upcoming.timestamp_utc
    session.observed_until_utc = max(observed_until, upcoming.timestamp_utc + timedelta(minutes=TIMEFRAME_MINUTES[session.timeframe]))
    session.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    price = dec(upcoming.close)
    # max_steps enforcement: auto-complete once the cursor has advanced
    # max_steps positions past the session's initial warm-up cursor.
    if session.max_steps:
        initial_cursor = db.scalar(
            select(AccountSnapshot.cursor)
            .where(AccountSnapshot.session_id == session.id)
            .order_by(AccountSnapshot.id)
            .limit(1)
        )
        base = initial_cursor if initial_cursor is not None else 0
        if session.cursor - base >= session.max_steps:
            _finish_session_at_mark(db, session, "达到最大训练步数自动完成")
            db.commit()
            return session_payload(db, session, delta_rows=[upcoming])
    if position:
        _snapshot(db, session, position, price)
    db.commit()
    return session_payload(db, session, delta_rows=[upcoming])


def place_order(db: Session, session: TrainingSession, payload) -> dict:
    if session.status not in {"running", "paused"}:
        raise ValueError("训练已结束")
    # H-look: optimistic-concurrency guard – reject stale client submissions.
    expected_cursor = getattr(payload, "expected_cursor", None)
    if expected_cursor is not None and expected_cursor != session.cursor:
        raise ValueError(f"客户端游标不一致：期望 {expected_cursor}，当前 {session.cursor}，请刷新后重试")
    client_bar_time = getattr(payload, "client_bar_time", None)
    if client_bar_time is not None:
        _ensure_market_times(db, session)
        if session.market_cursor_utc:
            current_ts = int(session.market_cursor_utc.replace(tzinfo=timezone.utc).timestamp())
            if client_bar_time != current_ts:
                raise ValueError(f"客户端K线时间不一致：期望 {client_bar_time}，当前 {current_ts}，请刷新后重试")
    existing = _existing_idempotent_order(db, session, payload.idempotency_key)
    if existing:
        return session_payload(db, session, delta_rows=[])
    position = db.get(Position, session.id)
    item = _instrument(db, session)
    quantity = dec(payload.quantity)
    if quantity <= ZERO:
        raise ValueError("数量必须大于 0")
    # C4: when the current position is already liquidatable, force-close it
    # first so the ledger reflects the true account state, then reject the
    # new order — the trader cannot add exposure to a dead account.
    if payload.side != "close" and position and position.side:
        mark_for_liq = _mark_price(db, session)
        if _liquidation_required(session, position, item, mark_for_liq):
            _close_position(db, session, position, item, mark_for_liq, "强制平仓")
            _snapshot(db, session, position, mark_for_liq)
            session.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.commit()
            raise ValueError("账户已触发强平，本次下单已被拒绝")
    if payload.side == "close":
        result = _close_position(db, session, position, item, _mark_price(db, session), "手动平仓", idempotency_key=payload.idempotency_key)
        if not result:
            raise ValueError("当前没有持仓")
    else:
        if not (payload.plan or "").strip():
            raise ValueError("开仓前必须填写交易计划")
        mark = _mark_price(db, session)
        # H-Exec: market orders fill at the next 1m open when data exists
        # after the cursor (realistic next-print fill); otherwise the current
        # bar close is the best available proxy.
        next_bar = _next_1m_bar(db, session)
        base_price = dec(next_bar.open) if next_bar is not None else mark
        fill_market_time = next_bar.timestamp_utc if next_bar is not None else (session.training_cursor_utc or session.market_cursor_utc)
        price = _execution_price(item, base_price, payload.side)
        stop_loss = dec(payload.stop_loss)
        take_profit = dec(payload.take_profit)
        requested_leverage = payload.leverage or position.leverage or 10
        if requested_leverage < item.leverage_min or requested_leverage > item.leverage_max:
            raise ValueError("杠杆超出品种范围")
        if stop_loss <= ZERO or take_profit <= ZERO:
            raise ValueError("开仓必须同时设置有效的止损价和止盈价")
        if payload.side == "long" and not (stop_loss < price < take_profit):
            raise ValueError("做多时，止损价必须低于成交价，止盈价必须高于成交价")
        if payload.side == "short" and not (take_profit < price < stop_loss):
            raise ValueError("做空时，止盈价必须低于成交价，止损价必须高于成交价")
        if payload.risk_percent:
            risk_percent = dec(payload.risk_percent)
            if risk_percent <= ZERO:
                raise ValueError("单笔风险比例必须大于 0")
            # Risk is the amount of equity allowed to be lost at the stop.
            # Leverage only changes the margin required for the resulting
            # position; it must not multiply the user's actual risk budget.
            # M1: size off CURRENT equity (cash + unrealized), not the initial
            # deposit, so compounding and drawdowns correctly scale risk.
            current_equity = _equity(session, position, mark, item)
            if current_equity <= ZERO:
                raise ValueError("当前权益为负，无法按风险比例开仓")
            risk_budget = current_equity * risk_percent / Decimal("100")
            risk_per_unit = _risk_per_unit(item, price, stop_loss, payload.side)
            if risk_per_unit <= ZERO:
                raise ValueError("无法根据止损价计算仓位")
            quantity_step = Decimal("1").scaleb(-item.quantity_precision)
            risk_qty = (risk_budget / risk_per_unit).quantize(quantity_step, rounding=ROUND_DOWN)
            # M2: also cap by available margin so a large risk budget cannot
            # produce a quantity that immediately fails the margin check.
            available_margin = dec(session.cash)
            if position.side == payload.side and dec(position.quantity) > ZERO:
                available_margin -= abs(dec(position.avg_price) * dec(position.quantity) * dec(item.contract_size)) / Decimal(str(position.leverage or requested_leverage))
            per_unit_margin = abs(price * dec(item.contract_size)) / Decimal(str(requested_leverage)) + abs(price * dec(item.contract_size) * dec(item.taker_fee_rate))
            if per_unit_margin > ZERO and available_margin > ZERO:
                margin_qty = (available_margin / per_unit_margin).quantize(quantity_step, rounding=ROUND_DOWN)
                quantity = min(risk_qty, margin_qty)
            else:
                quantity = risk_qty
            # When risk_percent is provided it fully determines size (the
            # numeric quantity field is a required schema placeholder).
        quantity_step = Decimal("1").scaleb(-item.quantity_precision)
        if quantity != quantity.quantize(quantity_step, rounding=ROUND_DOWN):
            raise ValueError(f"数量最多支持 {item.quantity_precision} 位小数")
        if quantity < dec(item.min_quantity):
            raise ValueError(f"按当前风险比例计算出的仓位低于最小下单量 {item.min_quantity}")
        # C2: on reverse, close the old position at MARK price (not at the
        # new-side execution price) so spread/slippage is applied only once.
        if position.side and position.side != payload.side:
            _close_position(db, session, position, item, mark, "反向开仓自动平仓")
        current_qty = dec(position.quantity)
        new_qty = current_qty + quantity if position.side == payload.side else quantity
        avg = ((dec(position.avg_price) * current_qty) + (price * quantity)) / new_qty if current_qty and position.side == payload.side else price
        # C1: when pyramiding, re-validate SL/TP against the NEW average price.
        if current_qty > ZERO and position.side == payload.side:
            if payload.side == "long" and not (stop_loss < avg < take_profit):
                raise ValueError("加仓后，止损价必须低于新均价，止盈价必须高于新均价")
            if payload.side == "short" and not (take_profit < avg < stop_loss):
                raise ValueError("加仓后，止盈价必须低于新均价，止损价必须高于新均价")
        fee = abs(price * quantity * dec(item.taker_fee_rate) * dec(item.contract_size))
        required = abs(price * quantity * dec(item.contract_size)) / Decimal(str(requested_leverage))
        existing_required = abs(dec(position.avg_price) * current_qty * dec(item.contract_size)) / Decimal(str(position.leverage or requested_leverage)) if current_qty and position.side else ZERO
        if existing_required + required + fee > dec(session.cash):
            raise ValueError("保证金不足")
        session.cash = money(dec(session.cash) - fee)
        position.side, position.quantity, position.avg_price, position.leverage = payload.side, str(new_qty), str(avg), requested_leverage
        position.stop_loss, position.take_profit = str(stop_loss), str(take_profit)
        order_note = {"idempotency_key": payload.idempotency_key, "plan": payload.plan.strip()}
        order = Order(session_id=session.id, side=payload.side, quantity=str(quantity), order_type="market", status="filled", created_at=datetime.now(timezone.utc).replace(tzinfo=None), market_time_utc=fill_market_time, fill_price=str(price), fee=money(fee), idempotency_key=payload.idempotency_key, note=json.dumps(order_note, ensure_ascii=False))
        db.add(order)
    session.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    _snapshot(db, session, position, _mark_price(db, session))
    try:
        db.commit()
    except IntegrityError:
        # The unique session/idempotency index is the final guard when two
        # browser requests race before either one can see the other's row.
        db.rollback()
        if payload.idempotency_key and _existing_idempotent_order(db, session, payload.idempotency_key):
            return session_payload(db, session, delta_rows=[])
        raise
    return session_payload(db, session, delta_rows=[])


def update_risk(db: Session, session: TrainingSession, payload) -> dict:
    position = db.get(Position, session.id)
    if not position or not position.side:
        raise ValueError("当前没有持仓")
    stop_loss = dec(payload.stop_loss)
    take_profit = dec(payload.take_profit)
    entry = dec(position.avg_price)
    if stop_loss <= ZERO or take_profit <= ZERO:
        raise ValueError("止损价和止盈价都必须填写有效价格")
    if position.side == "long" and not (stop_loss < entry < take_profit):
        raise ValueError("做多时，止损价必须低于开仓均价，止盈价必须高于开仓均价")
    if position.side == "short" and not (take_profit < entry < stop_loss):
        raise ValueError("做空时，止盈价必须低于开仓均价，止损价必须高于开仓均价")
    position.stop_loss = str(stop_loss)
    position.take_profit = str(take_profit)
    db.commit()
    return session_payload(db, session, delta_rows=[])


def add_note(db: Session, session: TrainingSession, payload) -> dict:
    db.add(TradeNote(session_id=session.id, plan=payload.plan, tags_json=json.dumps(payload.tags, ensure_ascii=False), confidence=payload.confidence, mood=payload.mood, followed_plan=None if payload.followed_plan is None else int(payload.followed_plan), exit_reason=payload.exit_reason, created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()
    return {"ok": True}


def switch_timeframe(db: Session, session: TrainingSession, timeframe: str) -> dict:
    if session.status in {"completed", "abandoned"}:
        raise ValueError("已结束的训练不能切换周期")
    position = db.get(Position, session.id)
    existing_orders = db.scalar(select(func.count(Order.id)).where(Order.session_id == session.id)) or 0
    if (position and position.side) or existing_orders:
        raise ValueError("本局已有交易记录，不能切换周期；请新建训练以避免破坏复盘数据")
    if timeframe == session.timeframe:
        return session_payload(db, session)
    _ensure_market_times(db, session)
    if not session.market_start_utc or not session.market_cursor_utc:
        raise ValueError("当前训练位置无对应行情")
    target_source = preferred_data_source(db, session.symbol, timeframe)
    source = target_source if target_source != "mixed" else None
    available = read_candles(db, session.symbol, timeframe, limit=MIN_REQUIRED_CANDLES[timeframe], source=source)
    if len(available) < MIN_REQUIRED_CANDLES[timeframe]:
        raise ValueError(f"真实 {target_source} 数据不足 {MIN_REQUIRED_CANDLES[timeframe]} 根 {timeframe} K 线，无法切换")

    old_tf_minutes = TIMEFRAME_MINUTES[session.timeframe]
    new_tf_minutes = TIMEFRAME_MINUTES[timeframe]
    # End of the last fully observed bar. Switching must never show OHLC that
    # extends past this point (future leak) or rewind below it (replay cheat).
    last_seen_end = session.observed_until_utc or (session.market_cursor_utc + timedelta(minutes=old_tf_minutes))

    target_start = _first_at_or_after(db, session, timeframe, session.training_start_utc or session.market_start_utc)
    if new_tf_minutes >= old_tf_minutes:
        # Upgrade: only bars that have fully closed by last_seen_end.
        # Bar at T with width M closes at T+M; require T+M <= last_seen_end.
        query = select(Candle).where(
            Candle.symbol == session.symbol,
            Candle.timeframe == timeframe,
            Candle.timestamp_utc <= last_seen_end - timedelta(minutes=new_tf_minutes),
        ).order_by(Candle.timestamp_utc.desc()).limit(1)
        if source is not None:
            query = query.where(Candle.source == source)
        target_cursor = db.scalar(query)
    else:
        # Downgrade: last lower-TF bar that starts before last_seen_end.
        target_cursor = _last_at_or_before(db, session, timeframe, last_seen_end - timedelta(microseconds=1))
    if not target_start or not target_cursor:
        raise ValueError(f"{timeframe} 在当前训练时间范围内没有可用行情")
    if target_start.timestamp_utc > target_cursor.timestamp_utc:
        target_start = target_cursor
    # Only probe for existence here.  The full range is read once by
    # session_payload below, avoiding a second ORM materialization of all
    # 1-minute candles.
    visible = read_candles(db, session.symbol, timeframe, start=target_start.timestamp_utc, end=target_cursor.timestamp_utc, limit=1, source=source)
    if not visible:
        raise ValueError(f"{timeframe} 在当前训练时间范围内没有可用行情")

    # Rebase seed/cursor so report offsets map onto the new timeframe's rows.
    def _count_before(stamp: datetime) -> int:
        query = select(func.count(Candle.id)).where(
            Candle.symbol == session.symbol,
            Candle.timeframe == timeframe,
            Candle.timestamp_utc < stamp,
        )
        if source is not None:
            query = query.where(Candle.source == source)
        return int(db.scalar(query) or 0)

    def _count_between(start: datetime, end: datetime) -> int:
        query = select(func.count(Candle.id)).where(
            Candle.symbol == session.symbol,
            Candle.timeframe == timeframe,
            Candle.timestamp_utc >= start,
            Candle.timestamp_utc <= end,
        )
        if source is not None:
            query = query.where(Candle.source == source)
        return int(db.scalar(query) or 1)

    start_offset = _count_before(target_start.timestamp_utc)
    visible_count = max(1, _count_between(target_start.timestamp_utc, target_cursor.timestamp_utc))

    session.timeframe = timeframe
    session.data_source = target_source
    session.market_start_utc = target_start.timestamp_utc
    session.market_cursor_utc = target_cursor.timestamp_utc
    session.training_start_utc = target_start.timestamp_utc
    # training_cursor_utc remains the last genuinely advanced bar. The current
    # timeframe cursor may rewind to the latest fully closed coarse bar, while
    # observed_until_utc preserves the absolute anti-replay boundary.
    session.seed = int(start_offset)
    session.cursor = max(1, int(visible_count))
    session.cash = session.initial_equity
    session.realized_pnl = "0"
    session.report_json = None
    session.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.execute(delete(Order).where(Order.session_id == session.id))
    db.execute(delete(AccountSnapshot).where(AccountSnapshot.session_id == session.id))
    db.execute(delete(TradeNote).where(TradeNote.session_id == session.id))
    if position:
        position.side, position.quantity, position.avg_price, position.stop_loss, position.take_profit, position.unrealized_pnl = None, "0", "0", None, None, "0"
    db.add(AccountSnapshot(session_id=session.id, cursor=session.cursor, equity=session.initial_equity, cash=session.initial_equity, timestamp_utc=session.updated_at))
    db.commit()
    return session_payload(db, session)


def report(db: Session, session: TrainingSession) -> dict:
    snapshots = list(db.scalars(select(AccountSnapshot).where(AccountSnapshot.session_id == session.id).order_by(AccountSnapshot.id)).all())
    orders = list(db.scalars(select(Order).where(Order.session_id == session.id).order_by(Order.id)).all())
    initial = dec(session.initial_equity)
    equities = [dec(x.equity) for x in snapshots] or [initial]
    final_equity = equities[-1]
    peak = initial
    max_dd = ZERO
    for equity in equities:
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * Decimal("100") if peak else ZERO)
    def order_note_data(value: str | None) -> dict:
        try:
            parsed = json.loads(value or "{}")
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}

    pnls = []
    order_rows = []
    pending_entry_fee = ZERO
    opened_at_market: datetime | None = None
    total_holding_seconds = ZERO
    has_holding_time = False
    def order_market_time(item: Order) -> datetime | None:
        if item.market_time_utc:
            return item.market_time_utc
        if not snapshots:
            return None
        nearest_snapshot = min(snapshots, key=lambda snapshot: abs((snapshot.timestamp_utc - item.created_at).total_seconds()))
        return cursor_to_time.get(nearest_snapshot.cursor)
    # Batch cursor→timestamp map (one query) instead of per-snapshot _row_at.
    cursor_to_time: dict[int, datetime | None] = {}
    if snapshots:
        min_index = max(0, session.seed + max(snapshots[0].cursor - 1, 0))
        max_index = session.seed + max(snapshots[-1].cursor - 1, 0)
        batch = _rows_slice(db, session, min_index, max(1, max_index - min_index + 1))
        for snapshot in snapshots:
            index = session.seed + max(snapshot.cursor - 1, 0) - min_index
            if 0 <= index < len(batch):
                cursor_to_time[snapshot.cursor] = batch[index].timestamp_utc
            else:
                cursor_to_time[snapshot.cursor] = None
    snapshot_market_times = []
    for snapshot in snapshots:
        snapshot_market_times.append((snapshot.cursor, cursor_to_time.get(snapshot.cursor)))
    def order_snapshot_cursor(market_time: datetime | None) -> int | None:
        candidates = [(cursor, stamp) for cursor, stamp in snapshot_market_times if stamp is not None]
        if not candidates or market_time is None:
            return snapshots[-1].cursor if snapshots else None
        return min(candidates, key=lambda value: abs((value[1] - market_time).total_seconds()))[0]
    pending_entry_cursor: int | None = None
    pending_entry_row_indices: list[int] = []
    for item in orders:
        note_data = order_note_data(item.note)
        item_fee = dec(item.fee)
        market_time = order_market_time(item)
        if item.side != "close":
            pending_entry_fee += item_fee
            opened_at_market = opened_at_market or market_time
            entry_cursor = order_snapshot_cursor(market_time)
            pending_entry_cursor = pending_entry_cursor if pending_entry_cursor is not None else entry_cursor
            pending_entry_row_indices.append(len(order_rows))
            order_rows.append({"id": item.id, "side": item.side, "quantity": float(item.quantity), "price": float(item.fill_price or 0), "fee": float(item_fee), "total_fee": float(item_fee), "gross_pnl": None, "net_pnl": None, "snapshot_cursor": entry_cursor, "entry_snapshot_cursor": entry_cursor, "exit_snapshot_cursor": None, "note": note_data.get("plan", "") or note_data.get("reason", "") or ("" if _idempotency_key(item.note) else (item.note or ""))})
            continue
        stored_pnl = dec(note_data.get("pnl", "0"))
        entry_fee = dec(note_data["entry_fee"]) if "entry_fee" in note_data else pending_entry_fee
        gross_pnl = dec(note_data["gross_pnl"]) if "gross_pnl" in note_data else stored_pnl + item_fee
        net_pnl = dec(note_data["net_pnl"]) if "net_pnl" in note_data else stored_pnl - entry_fee
        pnls.append(net_pnl)
        holding_seconds = None
        if opened_at_market and market_time and market_time >= opened_at_market:
            holding_seconds = (market_time - opened_at_market).total_seconds()
            total_holding_seconds += Decimal(str(holding_seconds))
            has_holding_time = True
        exit_cursor = order_snapshot_cursor(market_time)
        for row_index in pending_entry_row_indices:
            order_rows[row_index]["exit_snapshot_cursor"] = exit_cursor
        order_rows.append({"id": item.id, "side": item.side, "quantity": float(item.quantity), "price": float(item.fill_price or 0), "fee": float(item_fee), "total_fee": float(entry_fee + item_fee), "gross_pnl": float(gross_pnl), "net_pnl": float(net_pnl), "holding_duration_seconds": holding_seconds, "snapshot_cursor": exit_cursor, "entry_snapshot_cursor": pending_entry_cursor, "exit_snapshot_cursor": exit_cursor, "note": note_data.get("reason", "") or (item.note or "")})
        opened_at_market = None
        pending_entry_fee = ZERO
        pending_entry_cursor = None
        pending_entry_row_indices = []
    training_start = session.training_start_utc
    training_end = session.training_cursor_utc or session.market_cursor_utc or training_start
    if opened_at_market and training_end and training_end >= opened_at_market:
        total_holding_seconds += Decimal(str((training_end - opened_at_market).total_seconds()))
        has_holding_time = True
    def iso_utc(value: datetime | None) -> str | None:
        return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if value else None
    wins = sum(1 for x in pnls if x > 0)
    losses = sum(1 for x in pnls if x < 0)
    gross_profit = sum((x for x in pnls if x > 0), ZERO)
    gross_loss = abs(sum((x for x in pnls if x < 0), ZERO))
    position = db.get(Position, session.id)
    # Breakeven trades (pnl == 0) are excluded from the win_rate denominator.
    result = {"session_id": session.id, "symbol": session.symbol, "timeframe": session.timeframe, "training_start": iso_utc(training_start), "training_end": iso_utc(training_end), "holding_duration_seconds": float(total_holding_seconds) if has_holding_time else None, "open_position": bool(position and position.side), "initial_equity": float(initial), "final_equity": float(final_equity), "return_pct": float((final_equity - initial) / initial * Decimal("100")) if initial else 0, "max_drawdown_pct": float(max_dd), "trade_count": len(pnls), "win_rate": float(wins / (wins + losses) * 100) if wins + losses else 0, "profit_factor": float(gross_profit / gross_loss) if gross_loss else (None if gross_profit else 0), "wins": wins, "losses": losses, "snapshots": [{"cursor": x.cursor, "equity": float(x.equity), "drawdown": float(x.drawdown)} for x in snapshots], "orders": order_rows}
    session.report_json = json.dumps(result, ensure_ascii=False)
    db.commit()
    return result


def trade_snapshot(db: Session, session: TrainingSession, entry_cursor: int, exit_cursor: int, timeframe: str | None = None) -> dict:
    """Return the actual market candles surrounding one completed trade."""
    if session.status != "completed":
        raise ValueError("训练完成后才能查看交易快照")
    _ensure_market_times(db, session)
    entry_cursor = max(1, entry_cursor)
    exit_cursor = max(1, exit_cursor)
    snapshot_timeframe = timeframe or session.timeframe
    if snapshot_timeframe not in TIMEFRAME_MINUTES:
        raise ValueError("不支持的行情周期")
    original_entry = _row_at(db, session, max(0, session.seed + entry_cursor - 1))
    original_exit = _row_at(db, session, max(0, session.seed + exit_cursor - 1))
    entry_market_time = original_entry.timestamp_utc if original_entry else session.market_start_utc
    exit_market_time = original_exit.timestamp_utc if original_exit else session.market_cursor_utc
    if entry_market_time is None or exit_market_time is None:
        return {"session_id": session.id, "symbol": session.symbol, "timeframe": snapshot_timeframe, "entry_cursor": entry_cursor, "exit_cursor": exit_cursor, "entry_candle_time": None, "exit_candle_time": None, "candles": []}
    entry_row = _first_at_or_after(db, session, snapshot_timeframe, entry_market_time)
    exit_row = _last_at_or_before(db, session, snapshot_timeframe, exit_market_time)
    if entry_row is None:
        entry_row = _last_at_or_before(db, session, snapshot_timeframe, entry_market_time)
    if exit_row is None:
        exit_row = _first_at_or_after(db, session, snapshot_timeframe, exit_market_time)
    if entry_row is None or exit_row is None:
        return {"session_id": session.id, "symbol": session.symbol, "timeframe": snapshot_timeframe, "entry_cursor": entry_cursor, "exit_cursor": exit_cursor, "entry_candle_time": None, "exit_candle_time": None, "candles": []}
    low_time, high_time = sorted((entry_row.timestamp_utc, exit_row.timestamp_utc))
    padding = timedelta(minutes=TIMEFRAME_MINUTES[snapshot_timeframe] * 24)
    rows = read_candles(db, session.symbol, snapshot_timeframe, start=low_time - padding, end=high_time + padding, source=session.data_source if session.data_source != "mixed" else None)
    if not rows:
        return {"session_id": session.id, "symbol": session.symbol, "timeframe": snapshot_timeframe, "entry_cursor": entry_cursor, "exit_cursor": exit_cursor, "entry_candle_time": None, "exit_candle_time": None, "candles": []}
    candles = [candle_out(row, session) for row in rows]
    return {"session_id": session.id, "symbol": session.symbol, "timeframe": snapshot_timeframe, "entry_cursor": entry_cursor, "exit_cursor": exit_cursor, "entry_candle_time": candle_out(entry_row, session)["time"], "exit_candle_time": candle_out(exit_row, session)["time"], "candles": candles}


def complete_session(db: Session, session: TrainingSession) -> dict:
    # Idempotent complete: exit handlers / double-clicks may race; a second
    # call on an already-completed session returns the existing report.
    if session.status == "completed":
        return {"session": session_payload(db, session, full=True), "report": report(db, session)}
    if session.status not in {"running", "paused"}:
        raise ValueError("训练已结束")
    _finish_session_at_mark(db, session, "训练结束自动平仓")
    db.commit()
    return {"session": session_payload(db, session, full=True), "report": report(db, session)}


def delete_session(db: Session, session: TrainingSession) -> None:
    """Delete one training run and its ledger, without touching market data."""
    for model in (Order, Position, AccountSnapshot, TradeNote):
        db.execute(delete(model).where(model.session_id == session.id))
    db.delete(session)
    db.commit()


def delete_all_sessions(db: Session) -> dict[str, int]:
    """Delete the complete training archive while preserving market data/settings."""
    counts = {
        "orders": db.execute(delete(Order)).rowcount or 0,
        "positions": db.execute(delete(Position)).rowcount or 0,
        "snapshots": db.execute(delete(AccountSnapshot)).rowcount or 0,
        "notes": db.execute(delete(TradeNote)).rowcount or 0,
        "sessions": db.execute(delete(TrainingSession)).rowcount or 0,
    }
    db.commit()
    return counts


def session_payload(db: Session, session: TrainingSession, full: bool = False, delta_rows: list[Candle] | None = None) -> dict:
    if delta_rows is not None:
        candles = [candle_out(x, session) for x in delta_rows]
        last_price = dec(delta_rows[-1].close) if delta_rows else _mark_price(db, session)
    else:
        candles, last_price = _visible_payload(db, session, full=full)
    position = db.get(Position, session.id)
    item = _instrument(db, session)
    equity = _equity(session, position, last_price, item) if position else dec(session.cash)
    def payload_note(value: str | None) -> str | None:
        if value and value.startswith("idempotency:"):
            return None
        try:
            parsed = json.loads(value or "{}")
            if isinstance(parsed, dict):
                return parsed.get("plan") or parsed.get("reason") or ""
            return value
        except json.JSONDecodeError:
            return value
    training_start = int(session.training_start_utc.replace(tzinfo=timezone.utc).timestamp()) if session.training_start_utc and not (session.hidden_date and session.status != "completed") else None
    hidden = session.hidden_symbol and session.status != "completed"
    checkpoint = {}
    if session.checkpoint_json:
        try:
            parsed_checkpoint = json.loads(session.checkpoint_json)
            checkpoint = parsed_checkpoint if isinstance(parsed_checkpoint, dict) else {}
        except json.JSONDecodeError:
            checkpoint = {}
    instrument_payload = {"symbol": "TRAINING" if hidden else item.symbol, "market_type": item.market_type, "display_name": "Training instrument" if hidden else item.display_name, "price_precision": item.price_precision, "quantity_precision": item.quantity_precision, "min_quantity": item.min_quantity, "contract_size": item.contract_size, "leverage_min": item.leverage_min, "leverage_max": item.leverage_max, "taker_fee_rate": item.taker_fee_rate, "spread_mode": item.spread_mode, "spread_value": item.spread_value, "slippage_mode": item.slippage_mode, "slippage_value": item.slippage_value, "maintenance_margin_rate": item.maintenance_margin_rate}
    def order_payload(item: Order) -> dict:
        note_data: dict = {}
        try:
            parsed = json.loads(item.note or "{}")
            if isinstance(parsed, dict):
                note_data = parsed
        except json.JSONDecodeError:
            note_data = {}
        net_pnl = note_data.get("net_pnl") if item.side == "close" else None
        gross_pnl = note_data.get("gross_pnl") if item.side == "close" else None
        return {"id": item.id, "side": item.side, "quantity": float(item.quantity), "price": float(item.fill_price or 0), "fee": float(item.fee), "net_pnl": float(net_pnl) if net_pnl is not None else None, "gross_pnl": float(gross_pnl) if gross_pnl is not None else None, "reason": note_data.get("reason") if item.side == "close" else None, "note": payload_note(item.note)}
    initial_cursor = db.scalar(
        select(AccountSnapshot.cursor)
        .where(AccountSnapshot.session_id == session.id)
        .order_by(AccountSnapshot.id)
        .limit(1)
    )
    steps_used = max(0, session.cursor - int(initial_cursor if initial_cursor is not None else session.cursor))
    return {"id": session.id, "symbol": "TRAINING" if hidden else session.symbol, "actual_symbol": session.symbol if session.status == "completed" else None, "instrument": instrument_payload, "timeframe": session.timeframe, "data_source": session.data_source, "mode": session.mode, "status": session.status, "cursor": session.cursor, "steps_used": steps_used, "max_steps": session.max_steps, "training_start": training_start, "initial_equity": float(session.initial_equity), "cash": float(session.cash), "realized_pnl": float(session.realized_pnl), "equity": float(equity), "last_price": float(last_price), "candles": candles, "position": {"side": position.side, "quantity": float(position.quantity), "avg_price": float(position.avg_price), "leverage": position.leverage, "stop_loss": float(position.stop_loss) if position.stop_loss else None, "take_profit": float(position.take_profit) if position.take_profit else None, "unrealized_pnl": float(position.unrealized_pnl)} if position else None, "checkpoint": checkpoint, "orders": [order_payload(x) for x in db.scalars(select(Order).where(Order.session_id == session.id).order_by(Order.id)).all()]}
