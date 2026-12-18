from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import Base
from app.models import Candle, DataRange, Instrument
from app.services.market_data import (
    _aggregate,
    _exclude_demo_when_real_exists,
    is_incomplete_kline,
    read_candles,
)
from app.services.market_validator import gold_market_closed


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


def _candle(symbol: str, source: str, ts: datetime, timeframe: str = "1m", price: str = "100") -> Candle:
    return Candle(
        symbol=symbol,
        market_type="crypto-perp",
        source=source,
        timestamp_utc=ts,
        timeframe=timeframe,
        open=price,
        high=price,
        low=price,
        close=price,
        volume="1",
    )


# ---------------------------------------------------------------------------
# Incomplete last candle filter
# ---------------------------------------------------------------------------

def test_is_incomplete_kline_discards_future_close_time():
    now = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    # close_time is 30s in the future → incomplete
    open_ms = int(datetime(2026, 1, 15, 11, 59, 0, tzinfo=timezone.utc).timestamp() * 1000)
    close_ms = int(datetime(2026, 1, 15, 12, 0, 30, tzinfo=timezone.utc).timestamp() * 1000)
    item = [open_ms, "100", "101", "99", "100.5", "10", close_ms, "0", 0, "0", "0", "0"]
    assert is_incomplete_kline(item, now.replace(tzinfo=None), timedelta(minutes=1)) is True


def test_is_incomplete_kline_accepts_closed_bar():
    now = datetime(2026, 1, 15, 12, 5, 0, tzinfo=timezone.utc)
    open_ms = int(datetime(2026, 1, 15, 11, 59, 0, tzinfo=timezone.utc).timestamp() * 1000)
    close_ms = int(datetime(2026, 1, 15, 11, 59, 59, 999, tzinfo=timezone.utc).timestamp() * 1000)
    item = [open_ms, "100", "101", "99", "100.5", "10", close_ms, "0", 0, "0", "0", "0"]
    assert is_incomplete_kline(item, now.replace(tzinfo=None), timedelta(minutes=1)) is False


def test_is_incomplete_kline_falls_back_to_open_plus_interval():
    now = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    open_ms = int(datetime(2026, 1, 15, 11, 59, 0, tzinfo=timezone.utc).timestamp() * 1000)
    # No close_time field (len <= 6) — derive from open + interval
    item = [open_ms, "100", "101", "99", "100.5", "10"]
    # open 11:59 + 1m - 1ms = 11:59:59.999 which is < 12:00 → closed
    assert is_incomplete_kline(item, now.replace(tzinfo=None), timedelta(minutes=1)) is False
    # open 12:00 + 1m - 1ms = 12:00:59.999 which is > 12:00 → incomplete
    open_ms2 = int(datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    item2 = [open_ms2, "100", "101", "99", "100.5", "10"]
    assert is_incomplete_kline(item2, now.replace(tzinfo=None), timedelta(minutes=1)) is True


# ---------------------------------------------------------------------------
# Demo cleanup on CSV import / preferred source isolation
# ---------------------------------------------------------------------------

def test_exclude_demo_when_real_exists_drops_demo_rows(db: Session):
    base = datetime(2026, 1, 1, 0, 0)
    rows = [
        _candle("BTCUSDT", "demo", base + timedelta(minutes=i)) for i in range(5)
    ] + [
        _candle("BTCUSDT", "binance-futures", base + timedelta(minutes=10 + i)) for i in range(3)
    ]
    result = _exclude_demo_when_real_exists(db, "BTCUSDT", rows)
    assert all(row.source != "demo" for row in result)
    assert len(result) == 3


def test_exclude_demo_keeps_demo_when_no_real_data(db: Session):
    base = datetime(2026, 1, 1, 0, 0)
    rows = [_candle("BTCUSDT", "demo", base + timedelta(minutes=i)) for i in range(5)]
    result = _exclude_demo_when_real_exists(db, "BTCUSDT", rows)
    assert len(result) == 5


def test_exclude_demo_empty_rows(db: Session):
    assert _exclude_demo_when_real_exists(db, "BTCUSDT", []) == []


def test_rebuild_derived_excludes_demo_when_real_coexists(db: Session):
    """When both demo and binance-futures 1m rows exist, derived frames must
    only come from the real source — not a mix of demo + real."""
    from app.services.market_data import rebuild_derived_frames

    base = datetime(2026, 1, 1, 0, 0)
    # 10 demo minutes
    for i in range(10):
        db.add(_candle("BTCUSDT", "demo", base + timedelta(minutes=i), price="50"))
    # 10 real minutes (different timestamps so UNIQUE does not collide)
    for i in range(10):
        db.add(_candle("BTCUSDT", "binance-futures", base + timedelta(minutes=100 + i), price="100"))
    db.commit()

    rebuild_derived_frames(db, symbols=("BTCUSDT",))

    derived = read_candles(db, "BTCUSDT", "5m")
    # Only real-source minutes should produce derived 5m bars (2 buckets of 5)
    # Demo minutes are excluded entirely.
    for row in derived:
        # The aggregate source is set to DERIVED_SOURCE after rebuild
        assert row.source == "derived-from-1m"
        # All derived bars should have price near 100 (real), not 50 (demo)
        assert float(row.open) >= 90


# ---------------------------------------------------------------------------
# Gold market closed — Sunday evening open
# ---------------------------------------------------------------------------

def test_gold_sunday_evening_is_open():
    # Sunday 22:00 UTC — market reopens
    sunday_22 = datetime(2026, 1, 11, 22, 0)  # 2026-01-11 is a Sunday
    assert gold_market_closed(sunday_22) is False


def test_gold_sunday_afternoon_is_closed():
    sunday_12 = datetime(2026, 1, 11, 12, 0)
    assert gold_market_closed(sunday_12) is True


def test_gold_friday_evening_is_closed():
    friday_22 = datetime(2026, 1, 9, 22, 0)  # 2026-01-09 is a Friday
    assert gold_market_closed(friday_22) is True


def test_gold_saturday_is_closed():
    saturday = datetime(2026, 1, 10, 12, 0)
    assert gold_market_closed(saturday) is True


def test_gold_monday_daily_break_is_closed():
    # Winter (Jan) daily break is 22:00 UTC (17:00 ET).
    monday_22 = datetime(2026, 1, 12, 22, 0)
    assert gold_market_closed(monday_22) is True
    # 21:00 UTC in winter is still open (16:00 ET).
    monday_21 = datetime(2026, 1, 12, 21, 0)
    assert gold_market_closed(monday_21) is False


# ---------------------------------------------------------------------------
# Partial aggregate bars — stray minutes do not invent historical bars
# ---------------------------------------------------------------------------

def test_aggregate_skips_single_stray_minute_for_5m():
    """One isolated 1m row must not produce a fake 5m bar."""
    rows = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures",
               timestamp_utc=datetime(2026, 8, 25, 13, 30), timeframe="1m",
               open="100", high="101", low="99", close="100.5", volume="2"),
    ]
    assert _aggregate(rows, 5) == []


def test_aggregate_skips_two_minute_partial_for_5m():
    rows = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures",
               timestamp_utc=datetime(2026, 8, 25, 13, 50), timeframe="1m",
               open="100", high="101", low="99", close="100.5", volume="2"),
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures",
               timestamp_utc=datetime(2026, 8, 25, 13, 51), timeframe="1m",
               open="100.5", high="102", low="100", close="101.5", volume="3"),
    ]
    assert _aggregate(rows, 5) == []


def test_aggregate_emits_full_bucket():
    rows = [
        Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures",
               timestamp_utc=datetime(2026, 8, 25, 13, 50 + i), timeframe="1m",
               open="100", high="101", low="99", close="100.5", volume="2")
        for i in range(5)
    ]
    result = _aggregate(rows, 5)
    assert len(result) == 1
    assert result[0].timestamp_utc == datetime(2026, 8, 25, 13, 50)


# ---------------------------------------------------------------------------
# DataRange upsert — no duplicates on re-import
# ---------------------------------------------------------------------------

def test_datange_upsert_does_not_duplicate(db: Session):
    from app.services.market_data import import_gold_csv
    import csv
    import tempfile
    from pathlib import Path

    # Write a minimal valid CSV
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False, newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for i in range(120):
            ts = datetime(2026, 1, 1, 0, i) if i < 60 else datetime(2026, 1, 1, 1, i - 60)
            writer.writerow([ts.isoformat() + "Z", "2000", "2001", "1999", "2000.5", "1"])
        path = Path(f.name)

    try:
        result1 = import_gold_csv(db, path)
        assert result1["imported"] == 120
        ranges = db.scalars(select(DataRange).where(DataRange.symbol == "XAUUSD")).all()
        assert len(ranges) == 1

        # Re-import same data — should not create a second DataRange row
        result2 = import_gold_csv(db, path)
        assert result2["imported"] == 120
        ranges = db.scalars(select(DataRange).where(DataRange.symbol == "XAUUSD")).all()
        assert len(ranges) == 1
    finally:
        path.unlink(missing_ok=True)


def test_invalid_gold_csv_does_not_delete_existing_rows(db: Session, tmp_path):
    from app.services.market_data import import_gold_csv

    existing = _candle("XAUUSD", "csv", datetime(2026, 1, 1), price="2000")
    existing.market_type = "gold-cfd"
    db.add(existing)
    db.commit()
    path = tmp_path / "invalid.csv"
    path.write_text("timestamp,open,high,low,close\nnot-a-date,2000,2001,1999,2000\n", encoding="utf-8")

    with pytest.raises(ValueError, match="没有可导入"):
        import_gold_csv(db, path)
    assert db.scalar(select(Candle).where(Candle.source == "csv")).close == "2000"


def test_gold_csv_conflict_does_not_overwrite_dukascopy(db: Session, tmp_path):
    from app.services.market_data import import_gold_csv

    stamp = datetime(2026, 1, 1)
    native = _candle("XAUUSD", "dukascopy-xauusd-bid", stamp, price="2000")
    native.market_type = "gold-cfd"
    db.add(native)
    db.commit()
    path = tmp_path / "conflict.csv"
    path.write_text("timestamp,open,high,low,close,volume\n2026-01-01T00:00:00Z,3000,3001,2999,3000,1\n", encoding="utf-8")

    assert import_gold_csv(db, path)["imported"] == 1
    db.expire_all()
    preserved = db.scalar(select(Candle).where(Candle.symbol == "XAUUSD", Candle.timeframe == "1m", Candle.timestamp_utc == stamp))
    assert preserved.source == "dukascopy-xauusd-bid"
    assert preserved.open == "2000"
