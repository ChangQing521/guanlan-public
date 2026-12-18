from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db import Base
from app.models import AccountSnapshot, Candle, Instrument, Order, Position, TradeNote, TrainingSession
from app.services.engine import _check_stops, _close_position, _equity, _existing_idempotent_order, _execution_price, _liquidation_required, _risk_per_unit, advance, complete_session, delete_all_sessions, preferred_data_source, session_payload, switch_timeframe
from app.services.market_validator import gold_market_closed, validate_candles


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def make_session() -> TrainingSession:
    now = datetime(2025, 1, 1)
    return TrainingSession(id="test-session", symbol="BTCUSDT", timeframe="1m", data_source="binance-futures", mode="free", status="running", started_at=now, updated_at=now, cursor=1, initial_equity="1000", cash="1000", max_steps=1000, seed=0)


def make_instrument(**overrides: str) -> Instrument:
    values = {"symbol": "BTCUSDT", "market_type": "crypto-perp", "display_name": "BTC", "contract_size": "1", "taker_fee_rate": "0.0004", "spread_mode": "fixed", "spread_value": "2", "slippage_mode": "fixed", "slippage_value": "1", "maintenance_margin_rate": "0.005"}
    values.update(overrides)
    return Instrument(**values)


@pytest.mark.parametrize("side,expected_sign", [("long", 1), ("short", -1)])
def test_execution_cost_is_adverse_for_both_sides(side: str, expected_sign: int):
    price = _execution_price(make_instrument(), Decimal("100"), side)
    assert (price - Decimal("100")) * expected_sign > 0


def test_risk_per_unit_includes_contract_size_and_both_fees():
    instrument = make_instrument(contract_size="10", spread_value="2", slippage_value="1")
    risk = _risk_per_unit(instrument, Decimal("102"), Decimal("90"), "long")
    assert risk > Decimal("120")


def test_equity_marks_long_and_short_positions():
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    session = make_session()
    long_position = Position(session_id=session.id, side="long", quantity="2", avg_price="100", leverage=10, unrealized_pnl="0")
    short_position = Position(session_id=session.id, side="short", quantity="2", avg_price="100", leverage=10, unrealized_pnl="0")
    assert _equity(session, long_position, Decimal("110"), instrument) == Decimal("1020")
    assert _equity(session, short_position, Decimal("110"), instrument) == Decimal("980")


def test_liquidation_uses_marked_equity_and_maintenance_margin():
    session = make_session()
    session.cash = "10"
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, unrealized_pnl="0")
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0", maintenance_margin_rate="0.005")
    assert _liquidation_required(session, position, instrument, Decimal("80")) is True


def test_stop_is_evaluated_before_target_when_one_candle_hits_both(db: Session):
    session = make_session()
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, stop_loss="95", take_profit="105", unrealized_pnl="0")
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    db.add_all([session, position])
    db.commit()
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 1), open="100", high="106", low="94", close="102", volume="1")
    events = _check_stops(db, session, position, instrument, [candle])
    db.flush()
    assert events and events[0]["reason"] == "止损触发"
    assert position.side is None
    close_order = db.query(Order).filter(Order.side == "close").one()
    assert json.loads(close_order.note or "{}")["reason"] == "止损触发"


def test_close_pnl_deducts_entry_and_exit_fees(db: Session):
    session = make_session()
    position = Position(session_id=session.id, side="long", quantity="2", avg_price="100", leverage=10, unrealized_pnl="0")
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0.01")
    db.add_all([session, position, Order(session_id=session.id, side="long", quantity="2", order_type="market", status="filled", created_at=datetime(2025, 1, 1), fill_price="100", fee="2", idempotency_key="entry-1")])
    db.commit()
    result = _close_position(db, session, position, instrument, Decimal("110"), "手动平仓", idempotency_key="close-1")
    db.flush()
    assert result is not None
    # Gross PnL is 20; the exit fee is calculated from the actual fill price.
    assert Decimal(str(result["pnl"])) == Decimal("15.8")
    assert db.query(Order).filter(Order.idempotency_key == "close-1").count() == 1


def test_idempotency_prefers_dedicated_column(db: Session):
    session = make_session()
    order = Order(session_id=session.id, side="long", quantity="1", order_type="market", status="filled", created_at=datetime(2025, 1, 1), fill_price="100", fee="0", idempotency_key="same-request")
    db.add_all([session, order])
    db.commit()
    assert _existing_idempotent_order(db, session, "same-request") is order


def test_idempotency_keeps_legacy_note_compatibility(db: Session):
    session = make_session()
    order = Order(session_id=session.id, side="long", quantity="1", order_type="market", status="filled", created_at=datetime(2025, 1, 1), fill_price="100", fee="0", note="idempotency:legacy-request")
    db.add_all([session, order])
    db.commit()
    assert _existing_idempotent_order(db, session, "legacy-request") is order


def test_delete_all_sessions_removes_training_ledger_but_not_market_data(db: Session):
    first = make_session()
    second = make_session()
    second.id = "test-session-2"
    db.add_all([
        first,
        second,
        Position(session_id=first.id, side="long", quantity="1", avg_price="100"),
        Position(session_id=second.id, side=None, quantity="0", avg_price="0"),
        Order(session_id=first.id, side="long", quantity="1", order_type="market", status="filled", created_at=datetime(2025, 1, 1), fill_price="100", fee="0", idempotency_key="delete-1"),
        TradeNote(session_id=first.id, plan="test", created_at=datetime(2025, 1, 1)),
    ])
    db.commit()
    result = delete_all_sessions(db)
    assert result["sessions"] == 2
    assert result["orders"] == 1
    assert result["positions"] == 2
    assert db.query(TrainingSession).count() == 0
    assert db.query(Order).count() == 0


def test_market_validator_detects_duplicate_gap_and_bad_ohlc():
    rows = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="test", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 0), open="100", high="101", low="99", close="100", volume="1"),
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="test", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 0), open="100", high="101", low="99", close="100", volume="1"),
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="test", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 2), open="100", high="99", low="98", close="100", volume="1"),
    ]
    codes = {issue.code for issue in validate_candles(rows, "1m")}
    assert {"duplicate_timestamp", "gap", "invalid_ohlc"}.issubset(codes)


def test_gold_market_closed_sunday_evening_is_open():
    # Sunday 21:00 UTC should be treated as open (DST-agnostic).
    assert gold_market_closed(datetime(2025, 1, 5, 20, 0)) is True  # Sunday before open
    assert gold_market_closed(datetime(2025, 1, 5, 21, 0)) is False  # Sunday evening open
    assert gold_market_closed(datetime(2025, 1, 4, 12, 0)) is True  # Saturday
    assert gold_market_closed(datetime(2025, 1, 3, 22, 0)) is True  # Friday winter close (17 ET)
    assert gold_market_closed(datetime(2025, 1, 6, 22, 0)) is True  # weekday winter daily break


def test_validate_candles_skips_gold_weekend_gaps():
    # Friday winter close 22:00 → Sunday 21:00 is a scheduled closure, not a gap.
    rows = [
        Candle(symbol="XAUUSD", market_type="gold-cfd", source="test", timeframe="1m", timestamp_utc=datetime(2025, 1, 3, 21, 59), open="100", high="101", low="99", close="100", volume="1"),
        Candle(symbol="XAUUSD", market_type="gold-cfd", source="test", timeframe="1m", timestamp_utc=datetime(2025, 1, 5, 21, 0), open="100", high="101", low="99", close="100", volume="1"),
    ]
    codes = {issue.code for issue in validate_candles(rows, "1m")}
    assert "gap" not in codes


def test_market_validator_reports_non_finite_numbers_instead_of_crashing():
    row = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="test", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="Infinity", high="Infinity", low="1", close="1", volume="1")
    assert [issue.code for issue in validate_candles([row], "1m")] == ["invalid_number"]


def test_preferred_source_uses_derived_higher_timeframe(db: Session):
    db.add_all([
        Candle(symbol="XAUUSD", market_type="gold-cfd", source="derived-from-1m", timeframe="1d", timestamp_utc=datetime(2025, 1, day), open="100", high="101", low="99", close="100", volume="1")
        for day in range(1, 4)
    ])
    db.commit()
    assert preferred_data_source(db, "XAUUSD", "1d") == "derived-from-1m"


def test_blind_session_payload_hides_identity_until_completion(db: Session):
    session = make_session()
    session.hidden_symbol = 1
    session.hidden_date = 1
    session.training_start_utc = datetime(2025, 1, 1)
    db.add_all([session, make_instrument()])
    db.commit()

    active = session_payload(db, session)
    assert active["symbol"] == "TRAINING"
    assert active["actual_symbol"] is None
    assert active["instrument"]["symbol"] == "TRAINING"
    assert active["training_start"] is None

    session.status = "completed"
    completed = session_payload(db, session, full=True)
    assert completed["symbol"] == "BTCUSDT"
    assert completed["actual_symbol"] == "BTCUSDT"


def test_advance_completes_session_when_max_steps_reached(db: Session):
    session = make_session()
    session.max_steps = 1
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument()
    candles = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 0), open="100", high="101", low="99", close="100", volume="1"),
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 1), open="100", high="102", low="99", close="101", volume="1"),
    ]
    db.add_all([session, instrument, *candles, Position(session_id=session.id, side=None, quantity="0", avg_price="0")])
    db.commit()

    payload = advance(db, session)

    assert payload["status"] == "completed"
    assert payload["cursor"] == 2


def test_complete_session_auto_closes_open_position_at_current_mark(db: Session):
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, unrealized_pnl="0")
    entry = Order(session_id=session.id, side="long", quantity="1", order_type="market", status="filled", created_at=datetime(2025, 1, 1), fill_price="100", fee="0", idempotency_key="entry-exit-test")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="100", high="102", low="99", close="101", volume="1")
    db.add_all([session, instrument, position, entry, candle])
    db.commit()

    payload = complete_session(db, session)
    close_order = db.query(Order).filter(Order.session_id == session.id, Order.id != entry.id).one()
    saved_position = db.get(Position, session.id)

    assert payload["session"]["status"] == "completed"
    assert saved_position.side is None
    assert Decimal(str(close_order.fill_price)) == Decimal("101")
    assert payload["report"]["open_position"] is False


def test_complete_session_is_idempotent_when_already_completed(db: Session):
    """A second complete (exit-handler race / double click) returns the report
    instead of raising, so zombie finalize calls cannot fail noisily."""
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="100", high="102", low="99", close="101", volume="1")
    db.add_all([session, instrument, candle])
    db.commit()

    first = complete_session(db, session)
    second = complete_session(db, session)

    assert first["session"]["status"] == "completed"
    assert second["session"]["status"] == "completed"
    assert second["report"]["session_id"] == session.id


# ---------------------------------------------------------------------------
# C1 – after pyramid/add, re-validate SL/TP vs NEW average price
# ---------------------------------------------------------------------------

def test_c1_pyramid_rejects_stop_that_invalidates_new_average(db: Session):
    """Adding to a long at a higher price raises the avg; a stop between the
    old avg and the new avg must be rejected."""
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    # Existing long: avg=100, qty=10
    position = Position(session_id=session.id, side="long", quantity="10", avg_price="100", leverage=10, stop_loss="90", take_profit="120", unrealized_pnl="0")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="110", high="111", low="109", close="110", volume="1")
    db.add_all([session, instrument, position, candle])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    # Add 1 unit at 110 → new avg ≈ 100.91.  Stop=105 is above new avg → invalid.
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="105", take_profit="130", plan="pyramid test")
    with pytest.raises(ValueError, match="新均价"):
        place_order(db, session, payload)


def test_c1_pyramid_accepts_stop_valid_against_new_average(db: Session):
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    position = Position(session_id=session.id, side="long", quantity="10", avg_price="100", leverage=10, stop_loss="90", take_profit="120", unrealized_pnl="0")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="110", high="111", low="109", close="110", volume="1")
    db.add_all([session, instrument, position, candle])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    # Stop=95 is below new avg ≈ 100.91 → valid.
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="95", take_profit="130", plan="pyramid ok")
    result = place_order(db, session, payload)
    assert result["position"]["quantity"] == 11.0


# ---------------------------------------------------------------------------
# C2 – reverse order must not double-apply spread/slippage
# ---------------------------------------------------------------------------

def test_c2_reverse_close_uses_mark_not_new_side_execution_price(db: Session):
    """When reversing, the old position is closed at MARK price (single
    adverse adjustment), not at the new-side execution price (double)."""
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    # spread=2, slippage=1 → adjustment = 2/2 + 1 = 2
    instrument = make_instrument(spread_value="2", slippage_value="1", taker_fee_rate="0")
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, stop_loss="90", take_profit="120", unrealized_pnl="0")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="100", high="101", low="99", close="100", volume="1")
    db.add_all([session, instrument, position, candle])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    # Reverse to short.  Mark=100.  Close fill should be 100-2=98 (single adj).
    payload = OrderCreate(side="short", quantity="1", leverage=10, stop_loss="110", take_profit="80", plan="reverse test")
    place_order(db, session, payload)
    close_order = db.query(Order).filter(Order.session_id == session.id, Order.side == "close").one()
    # Single adverse adjustment: mark - (spread/2 + slippage) = 100 - 2 = 98
    assert Decimal(str(close_order.fill_price)) == Decimal("98")


# ---------------------------------------------------------------------------
# C3 – liquidation must still fire on 1m gaps (empty lower_rows)
# ---------------------------------------------------------------------------

def test_c3_liquidation_fires_on_parent_bar_when_lower_rows_empty(db: Session):
    """1m data gap: no lower rows exist, but parent bar close still triggers liquidation."""
    session = make_session()
    session.timeframe = "5m"  # higher TF so lower_rows queries 1m (which is absent)
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    session.cash = "5"
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0", maintenance_margin_rate="0.005")
    # Long at avg=100, qty=1.  equity(80) = 5 + (80-100) = -15 ≤ maintenance → liq.
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, stop_loss="50", take_profit="200", unrealized_pnl="0")
    # 5m parent bar closes at 80 → liquidation.  NO 1m candles exist (gap).
    parent = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="5m", timestamp_utc=datetime(2025, 1, 1, 0, 5), open="100", high="100", low="79", close="80", volume="1")
    db.add_all([session, instrument, position, parent])
    db.commit()

    advance(db, session)
    saved = db.get(Position, session.id)
    assert saved.side is None  # force-closed
    close_order = db.query(Order).filter(Order.session_id == session.id, Order.side == "close").one()
    assert "强制平仓" in json.loads(close_order.note or "{}").get("reason", "")


def test_c3_liquidation_at_parent_close_after_stops_survive(db: Session):
    """When lower rows exist and stops don't fire, parent-bar close liquidation
    must still be enforced."""
    session = make_session()
    session.timeframe = "5m"
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    session.cash = "5"
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0", maintenance_margin_rate="0.005")
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, stop_loss="50", take_profit="200", unrealized_pnl="0")
    # 1m row: low=85 > stop=50 so stop not hit; equity(85)=5+(85-100)=-10 ≤ maint → would liq at 85.
    # But we want to test the parent-close path: set cash so 1m low does NOT liq but close does.
    # equity(90) = 5+(90-100)=-5; maint(90)=0.45 → -5 ≤ 0.45 → liq at 90 too.
    # Use cash=20: equity(90)=20-10=10 > 0.45 → no liq at 90.  equity(80)=20-20=0 ≤ 0.4 → liq at 80.
    session.cash = "20"
    # 1m row inside the 5m bar range (00:05–00:09).  low=90 → equity(90)=10 > maint → no liq.
    lower_row = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 5), open="100", high="100", low="90", close="90", volume="1")
    # 5m bar close=80 triggers liquidation (equity=0 ≤ maint).
    parent = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="5m", timestamp_utc=datetime(2025, 1, 1, 0, 5), open="100", high="100", low="80", close="80", volume="1")
    db.add_all([session, instrument, position, lower_row, parent])
    db.commit()

    advance(db, session)
    saved = db.get(Position, session.id)
    assert saved.side is None


# ---------------------------------------------------------------------------
# C4 – reject new orders when existing position is already liquidatable
# ---------------------------------------------------------------------------

def test_c4_rejects_new_order_when_position_is_liquidatable(db: Session):
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    session.cash = "5"
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0", maintenance_margin_rate="0.005")
    # Mark=80 → equity = 5 + (80-100) = -15 ≤ maintenance → liquidatable
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, stop_loss="90", take_profit="120", unrealized_pnl="0")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="80", high="81", low="79", close="80", volume="1")
    db.add_all([session, instrument, position, candle])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="70", take_profit="90", plan="should fail")
    with pytest.raises(ValueError, match="强平"):
        place_order(db, session, payload)


# ---------------------------------------------------------------------------
# H1 – gap-through stop fill uses bar open when it gaps past the stop
# ---------------------------------------------------------------------------

def test_h1_long_stop_gap_through_fills_at_open(db: Session):
    """Long stop=95; bar opens at 90 (gap down).  Fill ref = min(90, 95) = 90."""
    session = make_session()
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, stop_loss="95", take_profit="120", unrealized_pnl="0")
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    db.add_all([session, position])
    db.commit()
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 1), open="90", high="100", low="85", close="95", volume="1")
    events = _check_stops(db, session, position, instrument, [candle])
    db.flush()
    assert events and events[0]["reason"] == "止损触发"
    close_order = db.query(Order).filter(Order.side == "close").one()
    # fill_ref = min(open=90, stop=95) = 90; no adverse adj → fill=90
    assert Decimal(str(close_order.fill_price)) == Decimal("90")


def test_h1_short_stop_gap_through_fills_at_open(db: Session):
    """Short stop=105; bar opens at 110 (gap up).  Fill ref = max(110, 105) = 110."""
    session = make_session()
    position = Position(session_id=session.id, side="short", quantity="1", avg_price="100", leverage=10, stop_loss="105", take_profit="80", unrealized_pnl="0")
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    db.add_all([session, position])
    db.commit()
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 1), open="110", high="115", low="100", close="105", volume="1")
    events = _check_stops(db, session, position, instrument, [candle])
    db.flush()
    assert events and events[0]["reason"] == "止损触发"
    close_order = db.query(Order).filter(Order.side == "close").one()
    assert Decimal(str(close_order.fill_price)) == Decimal("110")


def test_h1_stop_without_gap_fills_at_stop(db: Session):
    """No gap: bar opens above stop for a long → fill at stop price."""
    session = make_session()
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, stop_loss="95", take_profit="120", unrealized_pnl="0")
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    db.add_all([session, position])
    db.commit()
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 1), open="100", high="101", low="94", close="96", volume="1")
    events = _check_stops(db, session, position, instrument, [candle])
    db.flush()
    assert events and events[0]["reason"] == "止损触发"
    close_order = db.query(Order).filter(Order.side == "close").one()
    assert Decimal(str(close_order.fill_price)) == Decimal("95")


# ---------------------------------------------------------------------------
# H5 – max_drawdown_pct present in report
# ---------------------------------------------------------------------------

def test_h5_report_includes_max_drawdown_pct(db: Session):
    session = make_session()
    session.status = "completed"
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 2)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    # equity path: 1000 → 800 (dd=20%) → 900 (dd still 20% from peak 1000)
    db.add_all([
        session,
        instrument,
        Position(session_id=session.id, side=None, quantity="0", avg_price="0"),
        AccountSnapshot(session_id=session.id, cursor=1, equity="1000", cash="1000", drawdown="0", timestamp_utc=datetime(2025, 1, 1)),
        AccountSnapshot(session_id=session.id, cursor=2, equity="800", cash="800", drawdown="-20", timestamp_utc=datetime(2025, 1, 1, 1)),
        AccountSnapshot(session_id=session.id, cursor=3, equity="900", cash="900", drawdown="-10", timestamp_utc=datetime(2025, 1, 1, 2)),
    ])
    db.commit()

    from app.services.engine import report
    result = report(db, session)
    assert "max_drawdown_pct" in result
    assert result["max_drawdown_pct"] == pytest.approx(20.0)


# ---------------------------------------------------------------------------
# H-look – expected_cursor / client_bar_time mismatch → ValueError
# ---------------------------------------------------------------------------

def test_hlook_expected_cursor_mismatch_rejects_order(db: Session):
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="100", high="101", low="99", close="100", volume="1")
    db.add_all([session, instrument, Position(session_id=session.id, side=None, quantity="0", avg_price="0"), candle])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="90", take_profit="110", plan="test", expected_cursor=999)
    with pytest.raises(ValueError, match="游标不一致"):
        place_order(db, session, payload)


def test_hlook_matching_expected_cursor_allows_order(db: Session):
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="100", high="101", low="99", close="100", volume="1")
    db.add_all([session, instrument, Position(session_id=session.id, side=None, quantity="0", avg_price="0"), candle])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="90", take_profit="110", plan="test", expected_cursor=session.cursor)
    result = place_order(db, session, payload)
    assert result["position"]["side"] == "long"


# ---------------------------------------------------------------------------
# C4 – liquidation auto-closes the position before rejecting the new order
# ---------------------------------------------------------------------------

def test_c4_auto_liquidates_then_rejects_new_order(db: Session):
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    session.cash = "5"
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0", maintenance_margin_rate="0.005")
    position = Position(session_id=session.id, side="long", quantity="1", avg_price="100", leverage=10, stop_loss="90", take_profit="120", unrealized_pnl="0")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="80", high="81", low="79", close="80", volume="1")
    db.add_all([session, instrument, position, candle])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="70", take_profit="90", plan="should fail")
    with pytest.raises(ValueError, match="强平"):
        place_order(db, session, payload)
    # The liquidation itself must have been recorded and the position flattened.
    db.expire_all()
    saved = db.get(Position, session.id)
    assert saved.side is None
    close_order = db.query(Order).filter(Order.session_id == session.id, Order.side == "close").one()
    assert "强制平仓" in json.loads(close_order.note or "{}").get("reason", "")


# ---------------------------------------------------------------------------
# H-Exec – market orders fill at the next 1m open when data exists after cursor
# ---------------------------------------------------------------------------

def test_hexec_market_order_fills_at_next_1m_open(db: Session):
    """A next 1m bar exists after the cursor → base fill is that open, not the
    current bar close."""
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    current = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="100", high="101", low="99", close="100", volume="1")
    # Next 1m opens at 105 — the market order must fill there, not at close=100.
    nxt = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 1), open="105", high="106", low="104", close="105", volume="1")
    db.add_all([session, instrument, Position(session_id=session.id, side=None, quantity="0", avg_price="0"), current, nxt])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="90", take_profit="120", plan="next-open fill")
    result = place_order(db, session, payload)
    assert result["position"]["avg_price"] == pytest.approx(105.0)


def test_hexec_higher_timeframe_skips_minutes_inside_visible_bar(db: Session):
    session = make_session()
    session.timeframe = "1h"
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    current = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1h", timestamp_utc=datetime(2025, 1, 1), open="100", high="105", low="95", close="100", volume="1")
    already_visible = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 1), open="101", high="101", low="101", close="101", volume="1")
    executable = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 1, 0), open="110", high="111", low="109", close="110", volume="1")
    db.add_all([session, instrument, Position(session_id=session.id, side=None, quantity="0", avg_price="0"), current, already_visible, executable])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    result = place_order(db, session, OrderCreate(side="long", quantity="1", leverage=10, stop_loss="90", take_profit="120", plan="next parent open"))
    order = db.query(Order).filter(Order.side == "long").one()
    assert result["position"]["avg_price"] == pytest.approx(110.0)
    assert order.market_time_utc == datetime(2025, 1, 1, 1, 0)


def test_completed_payload_stops_at_training_cursor_and_reports_steps(db: Session):
    session = make_session()
    session.status = "completed"
    session.cursor = 205
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1, 0, 1)
    db.add_all([
        session,
        make_instrument(),
        AccountSnapshot(session_id=session.id, cursor=200, equity="1000", cash="1000", timestamp_utc=datetime(2025, 1, 1)),
        *[
            Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, minute), open="100", high="101", low="99", close="100", volume="1")
            for minute in range(3)
        ],
    ])
    db.commit()
    payload = session_payload(db, session, full=True)
    assert payload["steps_used"] == 5
    assert [row["time"] for row in payload["candles"]] == [1735689600, 1735689660]


def test_timeframe_round_trip_preserves_absolute_observation_horizon(db: Session):
    base = datetime(2025, 1, 1)
    session = make_session()
    session.timeframe = "1h"
    session.data_source = "binance-futures"
    session.cursor = 11
    session.training_start_utc = base
    session.training_cursor_utc = base.replace(hour=10)
    session.market_start_utc = base
    session.market_cursor_utc = base.replace(hour=10)
    session.observed_until_utc = base.replace(hour=11)
    hourly = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1h", timestamp_utc=base + timedelta(hours=index), open="100", high="101", low="99", close="100", volume="1")
        for index in range(300)
    ]
    four_hour = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="derived-from-1m", timeframe="4h", timestamp_utc=base + timedelta(hours=4 * index), open="100", high="101", low="99", close="100", volume="1")
        for index in range(60)
    ]
    db.add_all([session, make_instrument(), Position(session_id=session.id, side=None, quantity="0", avg_price="0"), *hourly, *four_hour])
    db.commit()

    coarse = switch_timeframe(db, session, "4h")
    assert coarse["data_source"] == "derived-from-1m"
    assert session.market_cursor_utc == base.replace(hour=4)
    assert session.observed_until_utc == base.replace(hour=11)

    fine = switch_timeframe(db, session, "1h")
    assert fine["data_source"] == "binance-futures"
    assert session.market_cursor_utc == base.replace(hour=10)
    assert session.observed_until_utc == base.replace(hour=11)


def test_hexec_market_order_falls_back_to_close_without_next_1m(db: Session):
    """No 1m data after the cursor → fill at the current bar close."""
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0")
    current = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="100", high="101", low="99", close="100", volume="1")
    db.add_all([session, instrument, Position(session_id=session.id, side=None, quantity="0", avg_price="0"), current])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="90", take_profit="120", plan="close fallback")
    result = place_order(db, session, payload)
    assert result["position"]["avg_price"] == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# M1 – risk budget uses CURRENT equity, not initial_equity
# ---------------------------------------------------------------------------

def test_m1_risk_budget_uses_current_equity(db: Session):
    """After profits, cash/equty > initial_equity, so a 1% risk budget must
    produce a larger quantity than one sized off the initial deposit."""
    session = make_session()
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    # initial_equity stays 1000, but current cash is 5000 (prior wins).
    session.cash = "5000"
    instrument = make_instrument(spread_value="0", slippage_value="0", taker_fee_rate="0", maintenance_margin_rate="0.005")
    candle = Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1), open="100", high="101", low="99", close="100", volume="1")
    db.add_all([session, instrument, Position(session_id=session.id, side=None, quantity="0", avg_price="0"), candle])
    db.commit()

    from app.schemas import OrderCreate
    from app.services.engine import place_order
    # risk_per_unit with zero spread/slippage/fees ≈ |100-90| = 10.
    # Off current equity: 1% of 5000 = 50 → qty ≈ 5.
    # Off initial equity: 1% of 1000 = 10 → qty ≈ 1.
    payload = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="90", take_profit="120", risk_percent="1", plan="m1 equity risk")
    result = place_order(db, session, payload)
    assert result["position"]["quantity"] == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# H-Steps – max_steps already covered above; keep an explicit regression
# ---------------------------------------------------------------------------

def test_hsteps_max_steps_zero_does_not_auto_complete(db: Session):
    session = make_session()
    session.max_steps = 0
    session.started_at = datetime(2025, 1, 1)
    session.updated_at = datetime(2025, 1, 1)
    session.training_start_utc = datetime(2025, 1, 1)
    session.training_cursor_utc = datetime(2025, 1, 1)
    session.market_start_utc = datetime(2025, 1, 1)
    session.market_cursor_utc = datetime(2025, 1, 1)
    instrument = make_instrument()
    candles = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 0), open="100", high="101", low="99", close="100", volume="1"),
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 1), open="100", high="102", low="99", close="101", volume="1"),
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m", timestamp_utc=datetime(2025, 1, 1, 0, 2), open="101", high="103", low="100", close="102", volume="1"),
    ]
    db.add_all([session, instrument, *candles, Position(session_id=session.id, side=None, quantity="0", avg_price="0")])
    db.commit()

    payload = advance(db, session)
    assert payload["status"] == "running"
    assert payload["cursor"] == 2
