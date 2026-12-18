from datetime import datetime
from decimal import Decimal

import pytest

from app.services.engine import _equity, _execution_price, _risk_per_unit, money
from app.services.market_data import TIMEFRAME_MINUTES, _aggregate, _make_aggregate
from app.models import Candle, Instrument, Position, TrainingSession
from app.schemas import OrderCreate, TrainingCreate


def test_timeframes_are_ordered():
    assert TIMEFRAME_MINUTES["1m"] < TIMEFRAME_MINUTES["5m"] < TIMEFRAME_MINUTES["15m"] < TIMEFRAME_MINUTES["1h"] < TIMEFRAME_MINUTES["1d"]


def test_execution_price_applies_adverse_cost():
    item = Instrument(symbol="BTCUSDT", market_type="crypto-perp", display_name="BTC", spread_mode="percentage", spread_value="0.0002", slippage_mode="percentage", slippage_value="0.0001")
    long_price = _execution_price(item, Decimal("100"), "long")
    short_price = _execution_price(item, Decimal("100"), "short")
    assert long_price > Decimal("100")
    assert short_price < Decimal("100")


def test_aggregate_keeps_real_source_when_all_inputs_are_real():
    rows = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timestamp_utc=None, timeframe="1m", open="100", high="101", low="99", close="100.5", volume="2"),
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timestamp_utc=None, timeframe="1m", open="100.5", high="102", low="100", close="101.5", volume="3"),
    ]
    aggregate = _make_aggregate(None, rows, rows[0])
    assert aggregate.source == "binance-futures"


def test_aggregate_treats_naive_candle_timestamps_as_utc():
    rows = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timestamp_utc=datetime(2026, 8, 25, 13, 50 + i), timeframe="1m", open="100", high="101", low="99", close="100.5", volume="2")
        for i in range(5)
    ]
    assert _aggregate(rows, 5)[0].timestamp_utc == datetime(2026, 8, 25, 13, 50)


def test_aggregate_skips_incomplete_buckets():
    # Only 2 of 5 expected 1m rows — must not emit a fake full 5m bar.
    rows = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timestamp_utc=datetime(2026, 8, 25, 13, 50), timeframe="1m", open="100", high="101", low="99", close="100.5", volume="2"),
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timestamp_utc=datetime(2026, 8, 25, 13, 51), timeframe="1m", open="100.5", high="102", low="100", close="101.5", volume="3"),
    ]
    assert _aggregate(rows, 5) == []


def test_training_initial_equity_is_user_configurable_and_positive():
    assert TrainingCreate().initial_equity == "1000"
    assert TrainingCreate(initial_equity="2500.50").initial_equity == "2500.50"
    with pytest.raises(ValueError):
        TrainingCreate(initial_equity="0")


def test_open_order_requires_both_risk_prices_but_close_does_not():
    with pytest.raises(ValueError):
        OrderCreate(side="long", quantity="1", leverage=10)
    with pytest.raises(ValueError):
        OrderCreate(side="short", quantity="1", leverage=10, stop_loss="67000")
    with pytest.raises(ValueError, match="交易计划"):
        OrderCreate(side="long", quantity="1", leverage=10, stop_loss="67000", take_profit="70000")
    order = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="67000", take_profit="70000", plan="趋势确认后入场")
    assert order.stop_loss == "67000"
    risk_order = OrderCreate(side="long", quantity="1", leverage=10, stop_loss="67000", take_profit="70000", risk_percent="1", plan="趋势确认后入场")
    assert risk_order.risk_percent == "1"
    assert OrderCreate(side="close", quantity="1", leverage=10).side == "close"


def test_ledger_keeps_sub_cent_fees():
    assert money(Decimal("0.0027")) == "0.00270000"


def test_gold_equity_uses_contract_size():
    session = TrainingSession(cash="1000", initial_equity="1000")
    position = Position(side="long", quantity="1", avg_price="2000", unrealized_pnl="0")
    instrument = Instrument(contract_size="100", taker_fee_rate="0", spread_mode="fixed", spread_value="0", slippage_mode="fixed", slippage_value="0")
    assert _equity(session, position, Decimal("1999"), instrument) == Decimal("900")


def test_risk_per_unit_includes_execution_costs():
    instrument = Instrument(contract_size="1", taker_fee_rate="0.0004", spread_mode="fixed", spread_value="2", slippage_mode="fixed", slippage_value="1")
    # Long entry at 100 fills at 102; stop at 90 exits at 88.  Fees are added
    # on both fills, so risk exceeds the raw 10-point price distance.
    assert _risk_per_unit(instrument, Decimal("102"), Decimal("90"), "long") > Decimal("12")
