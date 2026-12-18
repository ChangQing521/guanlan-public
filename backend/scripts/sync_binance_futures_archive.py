from __future__ import annotations

import argparse
import csv
import io
import math
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zipfile import BadZipFile

import httpx
from sqlalchemy import delete, func, select, text

SCRIPT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.db import DATA_DIR, SessionLocal  # noqa: E402
from app.models import Candle, DataRange  # noqa: E402


SOURCE = "binance-futures"
MARKET_TYPE = "crypto-perp"
INTERVAL = "1m"
TIMEFRAMES = ((5, "5m"), (15, "15m"), (60, "1h"), (240, "4h"), (1440, "1d"))
UPSERT_SQL = """
INSERT INTO candles (symbol, market_type, source, timestamp_utc, timeframe, open, high, low, close, volume)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(symbol, timeframe, timestamp_utc) DO UPDATE SET
  market_type = excluded.market_type,
  source = excluded.source,
  open = excluded.open,
  high = excluded.high,
  low = excluded.low,
  close = excluded.close,
  volume = excluded.volume
"""


class ArchiveFetchError(Exception):
    """Raised when an archive download is truncated or not a valid zip."""


def month_starts(start: date, end: date):
    current = start.replace(day=1)
    while current <= end:
        yield current
        current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)


def as_utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def archive_url(symbol: str, period: date, daily: bool) -> str:
    kind = "daily" if daily else "monthly"
    suffix = period.strftime("%Y-%m-%d") if daily else period.strftime("%Y-%m")
    return f"https://data.binance.vision/data/futures/um/{kind}/klines/{symbol}/{INTERVAL}/{symbol}-{INTERVAL}-{suffix}.zip"


def fetch_zip(client: httpx.Client, url: str) -> bytes | None:
    """Download a zip archive. None means missing (404).

    Raises ArchiveFetchError on truncated bodies or exhausted retries so the
    caller can count the failure instead of treating empty content as success.
    """
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            response = client.get(url)
            if response.status_code == 404:
                return None
            response.raise_for_status()
            content = response.content
            expected = response.headers.get("content-length")
            if expected is not None:
                try:
                    expected_len = int(expected)
                except ValueError:
                    expected_len = None
                if expected_len is not None and expected_len != len(content):
                    raise ArchiveFetchError(
                        f"truncated body for {url}: got {len(content)} bytes, expected {expected_len}"
                    )
            return content
        except ArchiveFetchError:
            # Do not silently accept a short body; retry then fail.
            last_error = ArchiveFetchError(f"truncated download: {url}")
            if attempt == 3:
                raise last_error
            time.sleep(2**attempt)
        except Exception as exc:
            last_error = exc
            if attempt == 3:
                print(f"  request failed: {url} ({exc})", flush=True)
                raise ArchiveFetchError(f"request failed: {url} ({exc})") from exc
            time.sleep(2**attempt)
    raise ArchiveFetchError(f"request failed: {url} ({last_error})")


def parse_zip(payload: bytes, symbol: str, start: datetime, end: datetime) -> list[dict]:
    rows: list[dict] = []
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            # Verify member CRCs before trusting the CSV stream.
            corrupt_member = archive.testzip()
            if corrupt_member is not None:
                raise BadZipFile(f"CRC check failed for member {corrupt_member}")
            csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
            if not csv_names:
                return rows
            with archive.open(csv_names[0], "r") as raw_file:
                text_file = io.TextIOWrapper(raw_file, encoding="utf-8-sig", newline="")
                for values in csv.reader(text_file):
                    if len(values) < 6:
                        continue
                    try:
                        raw_timestamp = int(float(values[0]))
                        # Spot archives switched to microseconds; supporting both keeps
                        # this importer safe if the archive format changes later.
                        divisor = 1_000_000 if raw_timestamp > 100_000_000_000_000 else 1_000
                        timestamp = datetime.fromtimestamp(raw_timestamp / divisor, tz=timezone.utc).replace(tzinfo=None)
                        open_value, high_value, low_value, close_value, volume = (str(values[index]) for index in (1, 2, 3, 4, 5))
                        if timestamp < start or timestamp > end:
                            continue
                        if min(float(open_value), float(high_value), float(low_value), float(close_value)) <= 0:
                            continue
                    except (ValueError, OverflowError):
                        # Header rows and malformed archive rows are ignored.
                        continue
                    rows.append({
                        "symbol": symbol,
                        "market_type": MARKET_TYPE,
                        "source": SOURCE,
                        "timestamp_utc": timestamp,
                        "timeframe": INTERVAL,
                        "open": open_value,
                        "high": high_value,
                        "low": low_value,
                        "close": close_value,
                        "volume": volume,
                    })
    except BadZipFile as exc:
        raise ArchiveFetchError(f"invalid zip archive: {exc}") from exc
    rows.sort(key=lambda item: item["timestamp_utc"])
    return rows


def upsert_candles(db, rows: list[dict]) -> None:
    if not rows:
        return
    def parameters(item: dict) -> tuple:
        timestamp = item["timestamp_utc"]
        timestamp_value = timestamp.strftime("%Y-%m-%d %H:%M:%S.%f") if isinstance(timestamp, datetime) else timestamp
        return (item["symbol"], item["market_type"], item["source"], timestamp_value, item["timeframe"], item["open"], item["high"], item["low"], item["close"], item["volume"])
    for offset in range(0, len(rows), 5000):
        batch = rows[offset : offset + 5000]
        db.connection().exec_driver_sql(
            UPSERT_SQL,
            [parameters(item) for item in batch],
        )
        db.commit()


def import_symbol(db, client: httpx.Client, symbol: str, start: datetime, end: datetime) -> tuple[int, int]:
    """Import archive months. Returns (imported_row_count, failure_count)."""
    total = 0
    failures = 0
    for period in month_starts(start.date(), end.date()):
        next_month = (period.replace(day=28) + timedelta(days=4)).replace(day=1)
        month_last_day = next_month - timedelta(days=1)
        period_start = max(start, datetime.combine(period, datetime.min.time()))
        period_end = min(end, datetime.combine(month_last_day, datetime.max.time()))
        monthly_url = archive_url(symbol, period, daily=False)
        try:
            payload = fetch_zip(client, monthly_url)
        except ArchiveFetchError as exc:
            failures += 1
            print(f"{symbol} {period:%Y-%m}: monthly failed ({exc})", flush=True)
            payload = None
        rows: list[dict] = []
        if payload is not None:
            try:
                rows = parse_zip(payload, symbol, period_start, period_end)
                print(f"{symbol} {period:%Y-%m}: monthly {len(rows):,}", flush=True)
            except ArchiveFetchError as exc:
                failures += 1
                print(f"{symbol} {period:%Y-%m}: monthly zip invalid ({exc})", flush=True)
                rows = []
        else:
            # The current month may not have a monthly archive yet. Try daily
            # archives so the importer can keep the tail current when available.
            day = period_start.date()
            last_day = period_end.date()
            while day <= last_day:
                try:
                    daily_payload = fetch_zip(client, archive_url(symbol, day, daily=True))
                except ArchiveFetchError as exc:
                    failures += 1
                    print(f"{symbol} {day}: daily failed ({exc})", flush=True)
                    day += timedelta(days=1)
                    continue
                if daily_payload is not None:
                    try:
                        rows.extend(parse_zip(daily_payload, symbol, period_start, period_end))
                    except ArchiveFetchError as exc:
                        failures += 1
                        print(f"{symbol} {day}: daily zip invalid ({exc})", flush=True)
                day += timedelta(days=1)
            print(f"{symbol} {period:%Y-%m}: daily fallback {len(rows):,} (failures so far: {failures})", flush=True)
        if rows:
            upsert_candles(db, rows)
            total += len(rows)
            partition = DATA_DIR / "market" / SOURCE / symbol / period.strftime("%Y") / period.strftime("%m")
            partition.mkdir(parents=True, exist_ok=True)
            try:
                import polars as pl

                pl.DataFrame(rows).with_columns(
                    [pl.col("open").cast(pl.Float64), pl.col("high").cast(pl.Float64), pl.col("low").cast(pl.Float64), pl.col("close").cast(pl.Float64), pl.col("volume").cast(pl.Float64)]
                ).write_parquet(partition / "1m-archive.parquet")
            except ImportError:
                pass
    if total:
        db.execute(delete(Candle).where(Candle.symbol == symbol, Candle.source == "demo"))
        db.commit()
    return total, failures


def sync_rest_range(db, client: httpx.Client, symbol: str, start: datetime, end: datetime) -> int:
    """Fill a narrow tail or repair window from the public Futures REST API."""
    cursor = start.replace(tzinfo=timezone.utc)
    end_aware = end.replace(tzinfo=timezone.utc)
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    total = 0
    while cursor <= end_aware:
        chunk_end = min(cursor + timedelta(minutes=1499), end_aware)
        response = client.get(
            "https://fapi.binance.com/fapi/v1/klines",
            params={"symbol": symbol, "interval": INTERVAL, "startTime": int(cursor.timestamp() * 1000), "endTime": int(chunk_end.timestamp() * 1000), "limit": 1500},
        )
        response.raise_for_status()
        rows = []
        for values in response.json():
            timestamp = datetime.fromtimestamp(values[0] / 1000, tz=timezone.utc).replace(tzinfo=None)
            # Discard the still-forming bar whose close_time has not elapsed.
            if len(values) > 6:
                close_time = datetime.fromtimestamp(values[6] / 1000, tz=timezone.utc).replace(tzinfo=None)
            else:
                close_time = timestamp + timedelta(minutes=1) - timedelta(milliseconds=1)
            if close_time > now_naive:
                continue
            if start <= timestamp <= end:
                rows.append({"symbol": symbol, "market_type": MARKET_TYPE, "source": SOURCE, "timestamp_utc": timestamp, "timeframe": INTERVAL, "open": str(values[1]), "high": str(values[2]), "low": str(values[3]), "close": str(values[4]), "volume": str(values[5])})
        upsert_candles(db, rows)
        total += len(rows)
        cursor = chunk_end + timedelta(minutes=1)
    return total


def bucket_start(timestamp: datetime, minutes: int) -> datetime:
    stamp = timestamp.replace(second=0, microsecond=0)
    epoch = int(stamp.replace(tzinfo=timezone.utc).timestamp())
    return datetime.fromtimestamp(epoch - (epoch % (minutes * 60)), tz=timezone.utc).replace(tzinfo=None)


def fmt(value: float) -> str:
    return f"{value:.12g}"


def upsert_derived(db, rows: list[dict]) -> None:
    if not rows:
        return
    def parameters(item: dict) -> tuple:
        timestamp = item["timestamp_utc"]
        timestamp_value = timestamp.strftime("%Y-%m-%d %H:%M:%S.%f") if isinstance(timestamp, datetime) else timestamp
        return (item["symbol"], item["market_type"], item["source"], timestamp_value, item["timeframe"], item["open"], item["high"], item["low"], item["close"], item["volume"])
    for offset in range(0, len(rows), 5000):
        batch = rows[offset : offset + 5000]
        db.connection().exec_driver_sql(
            UPSERT_SQL,
            [parameters(item) for item in batch],
        )
        db.commit()
    rows.clear()


DERIVED_SOURCE = "derived-from-1m"


def rebuild_derived(db, symbol: str) -> None:
    # Full rebuild from the canonical 1m archive store. Higher-TF rows are
    # recreated as derived-from-1m (not claimed as native binance-futures).
    db.execute(delete(Candle).where(Candle.symbol == symbol, Candle.timeframe.in_([item[1] for item in TIMEFRAMES])))
    db.commit()
    query = select(Candle).where(Candle.symbol == symbol, Candle.timeframe == "1m", Candle.source == SOURCE).order_by(Candle.timestamp_utc)
    states: dict[str, dict | None] = {timeframe: None for _, timeframe in TIMEFRAMES}
    output: dict[str, list[dict]] = {timeframe: [] for _, timeframe in TIMEFRAMES}
    counts: dict[str, int] = {timeframe: 0 for _, timeframe in TIMEFRAMES}
    seen = 0
    read_db = SessionLocal()
    try:
        for row in read_db.execute(query.execution_options(yield_per=10000)).scalars():
            seen += 1
            open_value, high_value, low_value, close_value, volume = (float(value) for value in (row.open, row.high, row.low, row.close, row.volume))
            for minutes, timeframe in TIMEFRAMES:
                stamp = bucket_start(row.timestamp_utc, minutes)
                state = states[timeframe]
                if state is None or state["timestamp_utc"] != stamp:
                    if state is not None:
                        # Emit only buckets with enough 1m rows (>=90% of the period).
                        min_needed = max(1, math.ceil(minutes * 0.9))
                        if counts[timeframe] >= min_needed:
                            output[timeframe].append(state)
                    states[timeframe] = {
                        "symbol": symbol,
                        "market_type": MARKET_TYPE,
                        "source": DERIVED_SOURCE,
                        "timestamp_utc": stamp,
                        "timeframe": timeframe,
                        "open": open_value,
                        "high": high_value,
                        "low": low_value,
                        "close": close_value,
                        "volume": volume,
                    }
                    counts[timeframe] = 1
                else:
                    state["high"] = max(state["high"], high_value)
                    state["low"] = min(state["low"], low_value)
                    state["close"] = close_value
                    state["volume"] += volume
                    counts[timeframe] += 1
                if len(output[timeframe]) >= 5000:
                    upsert_derived(db, output[timeframe])
            if seen % 500_000 == 0:
                print(f"{symbol}: aggregated {seen:,} 1m candles", flush=True)
    finally:
        read_db.close()
    for timeframe, state in states.items():
        if state is not None:
            minutes = next(m for m, tf in TIMEFRAMES if tf == timeframe)
            min_needed = max(1, math.ceil(minutes * 0.9))
            if counts[timeframe] >= min_needed:
                output[timeframe].append(state)
        upsert_derived(db, output[timeframe])
    print(f"{symbol}: derived frames rebuilt from {seen:,} 1m candles", flush=True)


def update_range(db, symbol: str) -> None:
    query = select(func.count(Candle.id), func.min(Candle.timestamp_utc), func.max(Candle.timestamp_utc)).where(Candle.symbol == symbol, Candle.timeframe == "1m", Candle.source == SOURCE)
    count, start, end = db.execute(query).one()
    if not count:
        return
    row = db.scalar(select(DataRange).where(DataRange.symbol == symbol, DataRange.timeframe == "1m"))
    if row is None:
        row = DataRange(symbol=symbol, timeframe="1m")
        db.add(row)
    row.start_utc, row.end_utc, row.candle_count, row.quality = start, end, count, "ok"
    db.commit()


def normalize_and_deduplicate(db, symbol: str) -> None:
    # SQLite stores DateTime values as text. Older imports used a seconds-only
    # format while the archive importer uses microseconds, so normalize before
    # the unique key is used to merge overlapping history.
    for timeframe in ("1m", "5m", "15m", "1h", "4h", "1d"):
        db.execute(
            text(
                """
                DELETE FROM candles
                WHERE symbol = :symbol
                  AND timeframe = :timeframe
                  AND id NOT IN (
                    SELECT MIN(id)
                    FROM candles
                    WHERE symbol = :symbol AND timeframe = :timeframe
                    GROUP BY substr(timestamp_utc, 1, 19)
                  )
                """
            ),
            {"symbol": symbol, "timeframe": timeframe},
        )
        db.execute(
            text("UPDATE candles SET timestamp_utc = substr(timestamp_utc, 1, 19) || '.000000' WHERE symbol = :symbol AND timeframe = :timeframe"),
            {"symbol": symbol, "timeframe": timeframe},
        )
    db.commit()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import Binance USD-M Futures monthly 1m klines into K-Line")
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    parser.add_argument("--start", default="2020-01-01")
    parser.add_argument("--end", default=None)
    parser.add_argument("--rest-only", action="store_true", help="Use the public REST API for a narrow repair window")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    start = as_utc_naive(datetime.fromisoformat(args.start))
    end = as_utc_naive(datetime.fromisoformat(args.end)) if args.end else datetime.now(timezone.utc).replace(tzinfo=None)
    client = httpx.Client(headers={"User-Agent": "KLineTrainer/0.1 archive-sync"}, timeout=90, follow_redirects=True)
    db = SessionLocal()
    try:
        for symbol in args.symbols:
            print(f"\n== {symbol}: {start:%Y-%m-%d} -> {end:%Y-%m-%d %H:%M} UTC ==", flush=True)
            normalize_and_deduplicate(db, symbol)
            if args.rest_only:
                imported = sync_rest_range(db, client, symbol, start, end)
                failures = 0
            else:
                imported, failures = import_symbol(db, client, symbol, start, end)
            print(f"{symbol}: imported/upserted {imported:,} archive rows (failures: {failures})", flush=True)
            rebuild_derived(db, symbol)
            update_range(db, symbol)
            if failures:
                print(f"{symbol}: WARNING {failures} archive download/zip failure(s); history may be incomplete", flush=True)
    finally:
        db.close()
        client.close()


if __name__ == "__main__":
    main()
