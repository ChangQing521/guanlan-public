from __future__ import annotations

import csv
import math
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable

import httpx

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ..db import DATA_DIR
from ..models import Candle, DataRange, Instrument
from .market_validator import gold_market_closed, validate_candles

TIMEFRAME_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}
# Higher-TF rows produced by aggregating the canonical 1m store. Native
# Binance higher-TF rows (source in NATIVE_CANDLE_SOURCES) are never
# overwritten by these derived bars.
DERIVED_SOURCE = "derived-from-1m"
NATIVE_CANDLE_SOURCES = frozenset({"binance-futures"})


def sync_proxy_url(proxy_port: int | None = None) -> str | None:
    """Return the proxy used for external market requests; empty env disables it."""
    fallback = f"http://127.0.0.1:{proxy_port or 7897}"
    value = os.getenv("KLINE_HTTP_PROXY", fallback).strip()
    return value or None


def d(value: str | float | int) -> Decimal:
    dec_value = Decimal(str(value))
    if not dec_value.is_finite():
        raise InvalidOperation("non-finite number")
    return dec_value


def seed_instruments(db: Session) -> None:
    instruments = [
        # Binance USDⓈ-M VIP 0 market orders use the 0.04% taker rate.
        Instrument(symbol="BTCUSDT", market_type="crypto-perp", display_name="Bitcoin Perpetual", price_precision=2, quantity_precision=4, min_quantity="0.001", contract_size="1", taker_fee_rate="0.0004", spread_value="0.0002", slippage_value="0.0001", maintenance_margin_rate="0.005"),
        Instrument(symbol="ETHUSDT", market_type="crypto-perp", display_name="Ethereum Perpetual", price_precision=2, quantity_precision=4, min_quantity="0.001", contract_size="1", taker_fee_rate="0.0004", spread_value="0.0002", slippage_value="0.0001", maintenance_margin_rate="0.005"),
        Instrument(symbol="XAUUSD", market_type="gold-cfd", display_name="Gold / US Dollar", price_precision=2, quantity_precision=2, min_quantity="0.01", contract_size="100", leverage_min=1, leverage_max=30, taker_fee_rate="0.0000", spread_mode="fixed", spread_value="0.30", slippage_mode="fixed", slippage_value="0.05", maintenance_margin_rate="0.02"),
    ]
    for item in instruments:
        if db.get(Instrument, item.symbol) is None:
            db.add(item)
    db.commit()


def fetch_binance_exchange_info(proxy_url: str | None = None) -> list[dict]:
    """Read currently tradable USDⓈ-M perpetuals from Binance."""
    with httpx.Client(proxy=proxy_url, headers={"User-Agent": "KLineTrainer/0.1"}, timeout=30) as client:
        response = client.get("https://fapi.binance.com/fapi/v1/exchangeInfo")
        response.raise_for_status()
        payload = response.json()
    return [
        item for item in payload.get("symbols", [])
        if item.get("contractType") == "PERPETUAL" and item.get("status") == "TRADING"
    ]


def ensure_binance_instrument(db: Session, symbol: str, metadata: dict | None = None) -> Instrument:
    symbol = symbol.upper()
    existing = db.get(Instrument, symbol)
    if existing:
        return existing
    metadata = metadata or {}
    filters = {item.get("filterType"): item for item in metadata.get("filters", [])}
    lot = filters.get("LOT_SIZE", {})
    price_filter = filters.get("PRICE_FILTER", {})
    min_quantity = lot.get("minQty", "0.001")
    tick_size = price_filter.get("tickSize", "0.01")
    price_precision = max(0, len(tick_size.rstrip("0").split(".")[-1]) if "." in tick_size else 0)
    quantity_precision = max(0, len(min_quantity.rstrip("0").split(".")[-1]) if "." in min_quantity else 0)
    item = Instrument(
        symbol=symbol,
        market_type="crypto-perp",
        display_name=f"{metadata.get('baseAsset', symbol)} Perpetual",
        price_precision=price_precision,
        quantity_precision=quantity_precision,
        min_quantity=min_quantity,
        contract_size="1",
        leverage_min=1,
        leverage_max=50,
        taker_fee_rate="0.0004",
        spread_value="0.0002",
        slippage_value="0.0001",
        maintenance_margin_rate="0.005",
    )
    db.add(item)
    db.flush()
    return item


def _aggregate(rows: list[Candle], minutes: int, *, min_coverage: float = 0.9, is_closed: Callable[[datetime], bool] | None = None) -> list[Candle]:
    """Aggregate 1m rows into a higher timeframe.

    A bucket is emitted only when it holds enough 1m rows to represent the
    period (``minutes * min_coverage``, at least 1). Incomplete buckets —
    including the still-forming tail of a sync or a partial session — are
    skipped rather than written as fake full bars.

    When ``is_closed`` is provided, coverage is measured against *expected
    open* minutes in the bucket (session calendar), not wall-clock minutes,
    so gold's daily break / weekend does not drop legitimate 4h/1d bars.
    """
    if minutes == 1:
        return rows
    out: list[Candle] = []
    bucket: list[Candle] = []
    bucket_start: datetime | None = None

    def expected_open_minutes(start: datetime) -> int:
        if is_closed is None:
            return minutes
        count = 0
        cursor = start
        for _ in range(minutes):
            if not is_closed(cursor):
                count += 1
            cursor += timedelta(minutes=1)
        return count

    def flush() -> None:
        nonlocal bucket, bucket_start
        if bucket and bucket_start is not None:
            expected = expected_open_minutes(bucket_start)
            min_needed = max(1, math.ceil(max(expected, 1) * min_coverage))
            if len(bucket) >= min_needed:
                out.append(_make_aggregate(bucket_start, bucket, rows[0]))
        # else: incomplete bucket → skipped

    for row in rows:
        stamp = row.timestamp_utc.replace(second=0, microsecond=0)
        # Candle timestamps are persisted as UTC-naive datetimes.  Calling
        # ``timestamp()`` directly on a naive datetime makes Python interpret
        # it in the computer's local timezone, which shifted crypto-derived
        # frames by eight hours on this machine.  Make the UTC meaning
        # explicit before calculating the bucket.
        aware = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
        epoch = int(aware.timestamp())
        current = datetime.fromtimestamp(epoch - (epoch % (minutes * 60)), tz=timezone.utc).replace(tzinfo=None)
        if bucket_start is None or current != bucket_start:
            flush()
            bucket_start, bucket = current, []
        bucket.append(row)
    flush()
    return out


def _make_aggregate(stamp: datetime, rows: list[Candle], template: Candle) -> Candle:
    sources = {row.source for row in rows}
    source = next(iter(sources)) if len(sources) == 1 else "mixed"
    return Candle(symbol=template.symbol, market_type=template.market_type, source=source, timestamp_utc=stamp, timeframe="derived", open=rows[0].open, high=str(max(d(x.high) for x in rows)), low=str(min(d(x.low) for x in rows)), close=rows[-1].close, volume=str(sum(d(x.volume) for x in rows)))


def _bucket_start(stamp: datetime, minutes: int) -> datetime:
    aware = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
    epoch = int(aware.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % (minutes * 60)), tz=timezone.utc).replace(tzinfo=None)


def _exclude_demo_when_real_exists(db: Session, symbol: str, rows: list[Candle]) -> list[Candle]:
    """Drop demo 1m rows when any non-demo source covers this symbol.

    Demo rows are synthetic filler for first-run UX. Once real market data
    (binance-futures / csv / dukascopy / derived) is present for the same
    symbol+timeframe, training and derived-frame rebuilds must not mix them.
    """
    if not rows:
        return rows
    if any(row.source != "demo" for row in rows):
        return [row for row in rows if row.source != "demo"]
    return rows


def read_candles(db: Session, symbol: str, timeframe: str, start: datetime | None = None, end: datetime | None = None, limit: int | None = None, source: str | None = None, offset: int | None = None) -> list[Candle]:
    query = select(Candle).where(Candle.symbol == symbol, Candle.timeframe == timeframe).order_by(Candle.timestamp_utc)
    if source:
        query = query.where(Candle.source == source)
    if start:
        query = query.where(Candle.timestamp_utc >= start)
    if end:
        query = query.where(Candle.timestamp_utc <= end)
    if offset is not None:
        query = query.offset(max(0, offset))
    if limit:
        query = query.limit(limit)
    return list(db.scalars(query).all())


def rebuild_derived_frames(db: Session, symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "XAUUSD"), start: datetime | None = None, end: datetime | None = None) -> None:
    """Rebuild display frames, limiting normal updates to the affected time buckets.

    Native Binance higher-TF rows (source in NATIVE_CANDLE_SOURCES) are never
    deleted or overwritten; derived replacements are written with
    source=DERIVED_SOURCE and only fill timestamps without a native bar.
    """
    for symbol in symbols:
        full_minute_rows = _exclude_demo_when_real_exists(db, symbol, read_candles(db, symbol, "1m")) if start is None or end is None else None
        for timeframe, minutes in TIMEFRAME_MINUTES.items():
            if timeframe == "1m":
                continue
            if start is None or end is None:
                minute_rows = full_minute_rows or []
                delete_query = delete(Candle).where(
                    Candle.symbol == symbol,
                    Candle.timeframe == timeframe,
                    Candle.source.notin_(NATIVE_CANDLE_SOURCES),
                )
            else:
                rebuild_start = _bucket_start(start, minutes)
                rebuild_end = _bucket_start(end, minutes)
                minute_rows = _exclude_demo_when_real_exists(
                    db, symbol, read_candles(db, symbol, "1m", start=rebuild_start, end=rebuild_end + timedelta(minutes=minutes - 1))
                )
                delete_query = delete(Candle).where(
                    Candle.symbol == symbol,
                    Candle.timeframe == timeframe,
                    Candle.timestamp_utc >= rebuild_start,
                    Candle.timestamp_utc <= rebuild_end,
                    Candle.source.notin_(NATIVE_CANDLE_SOURCES),
                )
            db.execute(delete_query)
            # The derived rows are unique on (symbol, timeframe, timestamp).
            # Flush the delete before inserting the replacement bucket so the
            # same transaction cannot see a stale unique-key row.
            db.flush()
            if not minute_rows:
                continue
            aggregates = _aggregate(
                minute_rows,
                minutes,
                min_coverage=0.9,
                is_closed=gold_market_closed if symbol == "XAUUSD" else None,
            )
            if not aggregates:
                continue
            # Keep native API/archive bars for the same bucket timestamps.
            native_stamps = set(
                db.scalars(
                    select(Candle.timestamp_utc).where(
                        Candle.symbol == symbol,
                        Candle.timeframe == timeframe,
                        Candle.timestamp_utc.in_([row.timestamp_utc for row in aggregates]),
                        Candle.source.in_(NATIVE_CANDLE_SOURCES),
                    )
                ).all()
            )
            for row in aggregates:
                row.timeframe = timeframe
                if row.timestamp_utc in native_stamps:
                    continue
                row.source = DERIVED_SOURCE
                db.add(row)
    db.commit()


def import_gold_csv(db: Session, path: Path, timezone_name: str = "UTC") -> dict:
    """Import common OHLC CSV formats into the 1m store and derived frames."""
    # ZoneInfo gives us a deterministic, dependency-free timezone conversion.
    # UTC/GMT do not need the tzdata package (often absent on Windows/slim images).
    if timezone_name.upper() in {"UTC", "Z", "GMT"}:
        tz = timezone.utc
    else:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(timezone_name)
    accepted = {"timestamp", "time", "date", "datetime"}
    good: list[Candle] = []
    errors: list[dict] = []
    now_limit = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = {str(h).strip().lower(): h for h in (reader.fieldnames or [])}
        time_key = next((headers[k] for k in accepted if k in headers), None)
        required = {"open", "high", "low", "close"}
        if not time_key or not required.issubset(headers):
            raise ValueError("CSV 必须包含 timestamp/date/time 与 open/high/low/close 字段")
        for row_number, row in enumerate(reader, start=2):
            try:
                raw_time = str(row[time_key]).strip().replace("Z", "+00:00")
                parsed = datetime.fromisoformat(raw_time)
                parsed = (parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed).astimezone(timezone.utc).replace(tzinfo=None)
                if parsed > now_limit:
                    raise ValueError("时间戳超出合理范围（未来时间）")
                values = [d(row[headers[key]]) for key in ("open", "high", "low", "close")]
                if min(values) <= 0 or values[1] < values[2] or values[1] < max(values[0], values[3]) or values[2] > min(values[0], values[3]):
                    raise ValueError("OHLC 不合法")
                volume = d(row.get(headers.get("volume", ""), "0") or "0")
                good.append(Candle(symbol="XAUUSD", market_type="gold-cfd", source="csv", timestamp_utc=parsed, timeframe="1m", open=str(values[0]), high=str(values[1]), low=str(values[2]), close=str(values[3]), volume=str(volume)))
            except (KeyError, ValueError, InvalidOperation) as exc:
                errors.append({"row": row_number, "message": str(exc)})
    good.sort(key=lambda row: row.timestamp_utc)
    if not good:
        detail = errors[0]["message"] if errors else "文件中没有行情记录"
        raise ValueError(f"CSV 中没有可导入的有效行情：{detail}")
    issues = validate_candles(good, "1m", check_gaps=False)
    if any(issue.code in {"duplicate_timestamp", "invalid_number", "invalid_value", "invalid_ohlc"} for issue in issues):
        errors.extend({"row": None, "message": issue.message, "timestamp": issue.timestamp} for issue in issues[:100])
        raise ValueError(f"CSV 行情校验失败：{errors[0]['message']}")
    try:
        # Merge this file into rows owned by CSV import. Do not erase CSV
        # history outside the uploaded timestamps, and never update a
        # conflicting Dukascopy/native row while merely retaining its label.
        imported_stamps = [row.timestamp_utc for row in good]
        for offset in range(0, len(imported_stamps), 500):
            db.execute(delete(Candle).where(
                Candle.symbol == "XAUUSD",
                Candle.timeframe == "1m",
                Candle.source == "csv",
                Candle.timestamp_utc.in_(imported_stamps[offset:offset + 500]),
            ))
        db.execute(delete(Candle).where(
            Candle.symbol == "XAUUSD",
            Candle.timeframe == "1m",
            Candle.source == "demo",
        ))
        # Drop derived XAUUSD frames rebuilt from owned sources so re-imports do
        # not hit UNIQUE conflicts. Native bars stay.
        db.execute(delete(Candle).where(
            Candle.symbol == "XAUUSD",
            Candle.timeframe != "1m",
            Candle.source == DERIVED_SOURCE,
        ))
        if good:
            # Upsert protects against any residual concurrent native/derived row.
            values = [
                {
                    "symbol": row.symbol,
                    "market_type": row.market_type,
                    "source": row.source,
                    "timestamp_utc": row.timestamp_utc,
                    "timeframe": row.timeframe,
                    "open": row.open,
                    "high": row.high,
                    "low": row.low,
                    "close": row.close,
                    "volume": row.volume,
                }
                for row in good
            ]
            stmt = sqlite_insert(Candle).values(values)
            db.execute(stmt.on_conflict_do_nothing(index_elements=["symbol", "timeframe", "timestamp_utc"]))
            db.flush()
            # Write parquet grouped by each candle's own year/month, not the first row's.
            try:
                import polars as pl
                parquet_groups: dict[tuple[str, str], list[Candle]] = defaultdict(list)
                for candle in good:
                    parquet_groups[(candle.timestamp_utc.strftime("%Y"), candle.timestamp_utc.strftime("%m"))].append(candle)
                for (year, month), group in parquet_groups.items():
                    partition = DATA_DIR / "market" / "csv" / "XAUUSD" / year / month
                    partition.mkdir(parents=True, exist_ok=True)
                    first_stamp, last_stamp = group[0].timestamp_utc, group[-1].timestamp_utc
                    filename = f"1m-{first_stamp:%Y%m%d%H%M}-{last_stamp:%Y%m%d%H%M}.parquet"
                    pl.DataFrame({"symbol": [x.symbol for x in group], "timestamp_utc": [x.timestamp_utc for x in group], "open": [float(x.open) for x in group], "high": [float(x.high) for x in group], "low": [float(x.low) for x in group], "close": [float(x.close) for x in group], "volume": [float(x.volume) for x in group], "timeframe": [x.timeframe for x in group]}).write_parquet(partition / filename)
            except ImportError:
                pass
            for timeframe, minutes in TIMEFRAME_MINUTES.items():
                if timeframe == "1m":
                    continue
                aggregates = _aggregate(good, minutes, min_coverage=0.9, is_closed=gold_market_closed)
                if not aggregates:
                    continue
                native_stamps = set(
                    db.scalars(
                        select(Candle.timestamp_utc).where(
                            Candle.symbol == "XAUUSD",
                            Candle.timeframe == timeframe,
                            Candle.timestamp_utc.in_([row.timestamp_utc for row in aggregates]),
                            Candle.source.in_(NATIVE_CANDLE_SOURCES),
                        )
                    ).all()
                )
                for row in aggregates:
                    row.timeframe = timeframe
                    if row.timestamp_utc in native_stamps:
                        continue
                    row.source = DERIVED_SOURCE
                    db.add(row)
            # Avoid duplicate DataRange rows on re-import.
            range_start, range_end, range_count = db.execute(
                select(func.min(Candle.timestamp_utc), func.max(Candle.timestamp_utc), func.count(Candle.id)).where(
                    Candle.symbol == "XAUUSD",
                    Candle.timeframe == "1m",
                    Candle.source != "demo",
                )
            ).one()
            range_row = db.scalar(select(DataRange).where(DataRange.symbol == "XAUUSD", DataRange.timeframe == "1m"))
            if range_row:
                range_row.start_utc = range_start
                range_row.end_utc = range_end
                range_row.candle_count = range_count
                range_row.quality = "ok" if not errors else "warning"
            else:
                db.add(DataRange(symbol="XAUUSD", timeframe="1m", start_utc=range_start, end_utc=range_end, candle_count=range_count, quality="ok" if not errors else "warning"))
            # Rebuild higher frames from ALL remaining 1m sources (csv + dukascopy)
            # so preferred training history is not left without derived bars.
            rebuild_derived_frames(db, symbols=("XAUUSD",))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"imported": len(good), "errors": errors[:100], "total_errors": len(errors)}


def is_incomplete_kline(item: list, now: datetime, interval: timedelta) -> bool:
    """Return True when a Binance kline array is still forming (close_time in the future).

    Binance kline layout: [open_time_ms, open, high, low, close, volume, close_time_ms, ...].
    A bar whose close_time has not elapsed is partial and must not be persisted.
    """
    if len(item) > 6:
        close_time = datetime.fromtimestamp(item[6] / 1000, tz=timezone.utc).replace(tzinfo=None)
    else:
        open_time = datetime.fromtimestamp(item[0] / 1000, tz=timezone.utc).replace(tzinfo=None)
        close_time = open_time + interval - timedelta(milliseconds=1)
    return close_time > now


def sync_binance_futures(
    db: Session,
    symbol: str,
    start: datetime | None = None,
    end: datetime | None = None,
    *,
    timeframe: str = "1m",
    cancel_check: Callable[[], bool] | None = None,
    progress_callback: Callable[[dict], None] | None = None,
    proxy_url: str | None = None,
) -> dict:
    """Fetch an arbitrary Binance Futures perpetual timeframe in resumable chunks.

    The endpoint returns at most 1,500 klines per request.  We advance the
    cursor by the requested interval instead of by one minute, so a 1d sync
    does not accidentally request or store 1,440 duplicate rows per day.
    """
    if timeframe not in TIMEFRAME_MINUTES:
        return {"source": "binance-futures", "status": "error", "inserted": 0, "message": f"不支持的周期：{timeframe}", "proxy": proxy_url}
    symbol = symbol.upper()
    interval_minutes = TIMEFRAME_MINUTES[timeframe]
    end_dt = end or datetime.now(timezone.utc)
    start_dt = start or (end_dt - timedelta(minutes=interval_minutes * 1000))
    start_utc = (start_dt.replace(tzinfo=timezone.utc) if start_dt.tzinfo is None else start_dt.astimezone(timezone.utc))
    end_utc = (end_dt.replace(tzinfo=timezone.utc) if end_dt.tzinfo is None else end_dt.astimezone(timezone.utc))
    start_naive = start_utc.replace(tzinfo=None)
    end_naive = end_utc.replace(tzinfo=None)
    interval = timedelta(minutes=interval_minutes)
    # Reject the still-forming bar: Binance returns a kline whose close_time
    # has not elapsed yet for the current interval. Storing it would persist
    # a partial OHLC that later changes.
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    chunk_size = 1500
    total_candles = max(0, int((end_utc - start_utc).total_seconds() // interval.total_seconds()) + 1)
    chunks_total = math.ceil(total_candles / chunk_size) if total_candles else 0
    cursor = start_utc
    fetched = 0
    chunks_completed = 0
    first_timestamp: datetime | None = None
    last_timestamp: datetime | None = None
    parquet_batches: dict[tuple[str, str], list[dict]] = {}
    cancelled = False
    sync_error: Exception | None = None
    skipped_incomplete = 0

    def report_progress(message: str, cursor_value: datetime) -> None:
        if progress_callback:
            progress_callback({
                "progress": min(95, 5 + round(chunks_completed / max(1, chunks_total) * 90)),
                "message": message,
                "cursor_utc": cursor_value.replace(tzinfo=None),
                "processed_count": fetched,
                "chunks_completed": chunks_completed,
            })

    try:
        with httpx.Client(proxy=proxy_url, headers={"User-Agent": "KLineTrainer/0.1"}, timeout=30) as client:
            while cursor <= end_utc:
                if cancel_check and cancel_check():
                    cancelled = True
                    break
                chunk_end = min(cursor + interval * (chunk_size - 1), end_utc)
                payload = None
                last_error: Exception | None = None
                for attempt in range(4):
                    try:
                        endpoint = ("https://fapi.binance.com" if attempt % 2 == 0 else "https://www.binance.com") + "/fapi/v1/klines"
                        response = client.get(endpoint, params={"symbol": symbol, "interval": timeframe, "startTime": int(cursor.timestamp() * 1000), "endTime": int(chunk_end.timestamp() * 1000), "limit": chunk_size})
                        response.raise_for_status()
                        payload = response.json()
                        break
                    except Exception as exc:
                        last_error = exc
                        if attempt < 3:
                            time.sleep(2 ** attempt)
                if payload is None:
                    raise last_error or RuntimeError("Binance 请求失败")
                if cancel_check and cancel_check():
                    cancelled = True
                    break
                if payload:
                    values_by_timestamp: dict[datetime, dict] = {}
                    for item in payload:
                        timestamp = datetime.fromtimestamp(item[0] / 1000, tz=timezone.utc).replace(tzinfo=None)
                        if is_incomplete_kline(item, now_naive, interval):
                            skipped_incomplete += 1
                            continue
                        if start_naive <= timestamp <= end_naive:
                            values_by_timestamp[timestamp] = {"symbol": symbol, "market_type": "crypto-perp", "source": "binance-futures", "timestamp_utc": timestamp, "timeframe": timeframe, "open": str(item[1]), "high": str(item[2]), "low": str(item[3]), "close": str(item[4]), "volume": str(item[5])}
                    batch = [values_by_timestamp[key] for key in sorted(values_by_timestamp)]
                    if batch:
                        excluded = sqlite_insert(Candle).excluded
                        db.execute(sqlite_insert(Candle).values(batch).on_conflict_do_update(index_elements=["symbol", "timeframe", "timestamp_utc"], set_={"market_type": excluded.market_type, "source": excluded.source, "open": excluded.open, "high": excluded.high, "low": excluded.low, "close": excluded.close, "volume": excluded.volume}))
                        db.commit()
                        fetched += len(batch)
                        first_timestamp = first_timestamp or batch[0]["timestamp_utc"]
                        last_timestamp = batch[-1]["timestamp_utc"]
                        for value in batch:
                            parquet_batches.setdefault((value["timestamp_utc"].strftime("%Y"), value["timestamp_utc"].strftime("%m")), []).append(value)
                chunks_completed += 1
                cursor = chunk_end + interval
                report_progress(f"正在同步第 {chunks_completed} / {chunks_total} 批 · 已写入 {fetched:,} 根 {timeframe} K 线", last_timestamp or chunk_end)
    except Exception as exc:
        db.rollback()
        sync_error = exc

    if not fetched:
        if cancelled:
            return {"source": "binance-futures", "status": "cancelled", "inserted": 0, "chunks_completed": chunks_completed, "chunks_total": chunks_total, "proxy": proxy_url}
        if sync_error:
            return {"source": "binance-futures", "status": "error", "inserted": 0, "message": f"Binance Futures 同步失败（代理：{proxy_url or '未启用'}）：{sync_error}", "proxy": proxy_url}
        return {"source": "binance-futures", "status": "empty", "inserted": 0, "proxy": proxy_url}

    if progress_callback:
        progress_callback({"progress": 97, "message": f"正在更新 {timeframe} 数据索引…", "cursor_utc": last_timestamp or start_utc, "processed_count": fetched, "chunks_completed": chunks_completed})
    db.execute(delete(Candle).where(Candle.symbol == symbol, Candle.source == "demo", Candle.timeframe == timeframe))
    db.commit()
    if timeframe == "1m":
        had_demo_rows = db.scalar(select(Candle.id).where(Candle.symbol == symbol, Candle.source == "demo").limit(1)) is not None
        if had_demo_rows:
            db.execute(delete(Candle).where(Candle.symbol == symbol, Candle.source == "demo"))
            db.commit()
        rebuild_derived_frames(db, symbols=(symbol,)) if had_demo_rows else rebuild_derived_frames(db, symbols=(symbol,), start=first_timestamp, end=last_timestamp)

    range_start, range_end, range_count = db.execute(select(func.min(Candle.timestamp_utc), func.max(Candle.timestamp_utc), func.count(Candle.id)).where(Candle.symbol == symbol, Candle.timeframe == timeframe, Candle.source == "binance-futures")).one()
    range_row = db.scalar(select(DataRange).where(DataRange.symbol == symbol, DataRange.timeframe == timeframe))
    if range_row and range_start is not None:
        range_row.start_utc, range_row.end_utc, range_row.candle_count = range_start, range_end, range_count
    elif range_start is not None:
        db.add(DataRange(symbol=symbol, timeframe=timeframe, start_utc=range_start, end_utc=range_end, candle_count=range_count, quality="ok"))
    try:
        import polars as pl
        for (year, month), batch in parquet_batches.items():
            partition = DATA_DIR / "market" / "binance-futures" / symbol / year / month
            partition.mkdir(parents=True, exist_ok=True)
            pl.DataFrame(batch).with_columns([pl.col("open").cast(pl.Float64), pl.col("high").cast(pl.Float64), pl.col("low").cast(pl.Float64), pl.col("close").cast(pl.Float64), pl.col("volume").cast(pl.Float64)]).write_parquet(partition / f"{timeframe}-real-{batch[0]['timestamp_utc']:%Y%m%d%H%M}.parquet")
    except ImportError:
        pass
    db.commit()
    if progress_callback:
        progress_callback({"progress": 99, "message": "正在更新数据范围与行情索引…", "cursor_utc": last_timestamp or start_utc, "processed_count": fetched, "chunks_completed": chunks_completed})
    if cancelled:
        return {"source": "binance-futures", "status": "cancelled", "inserted": fetched, "chunks_completed": chunks_completed, "chunks_total": chunks_total, "start": first_timestamp.isoformat() if first_timestamp else None, "end": last_timestamp.isoformat() if last_timestamp else None, "proxy": proxy_url}
    if sync_error:
        return {"source": "binance-futures", "status": "error", "inserted": fetched, "chunks_completed": chunks_completed, "chunks_total": chunks_total, "start": first_timestamp.isoformat() if first_timestamp else None, "end": last_timestamp.isoformat() if last_timestamp else None, "message": f"同步中断（代理：{proxy_url or '未启用'}）：{sync_error}", "proxy": proxy_url}
    return {"source": "binance-futures", "status": "completed", "inserted": fetched, "chunks_completed": chunks_completed, "chunks_total": chunks_total, "start": first_timestamp.isoformat() if first_timestamp else None, "end": last_timestamp.isoformat() if last_timestamp else None, "timeframe": timeframe, "skipped_incomplete": skipped_incomplete, "proxy": proxy_url}
