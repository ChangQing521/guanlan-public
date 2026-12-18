from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

SCRIPT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPT_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(SCRIPT_DIR))

import sync_binance_futures_archive as common  # noqa: E402
from app.db import SessionLocal  # noqa: E402


common.SOURCE = "dukascopy-xauusd-bid"
common.MARKET_TYPE = "gold-cfd"
SYMBOL = "XAUUSD"


def parse_day(payload: dict, start: datetime, end: datetime) -> list[dict]:
    times = payload.get("times") or []
    if not times:
        return []
    multiplier = float(payload["multiplier"])
    shift = int(payload["shift"])
    timestamp = int(payload["timestamp"])
    open_units = round(float(payload["open"]) / multiplier)
    high_units = round(float(payload["high"]) / multiplier)
    low_units = round(float(payload["low"]) / multiplier)
    close_units = round(float(payload["close"]) / multiplier)
    rows: list[dict] = []
    for index, delta in enumerate(times):
        timestamp += int(delta) * shift
        open_units += int(payload["opens"][index])
        high_units += int(payload["highs"][index])
        low_units += int(payload["lows"][index])
        close_units += int(payload["closes"][index])
        stamp = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).replace(tzinfo=None)
        if stamp < start or stamp > end:
            continue
        values = [x * multiplier for x in (open_units, high_units, low_units, close_units)]
        if min(values) <= 0 or values[1] < max(values[0], values[3]) or values[2] > min(values[0], values[3]):
            continue
        rows.append({
            "symbol": SYMBOL,
            "market_type": common.MARKET_TYPE,
            "source": common.SOURCE,
            "timestamp_utc": stamp,
            "timeframe": "1m",
            "open": f"{values[0]:.3f}",
            "high": f"{values[1]:.3f}",
            "low": f"{values[2]:.3f}",
            "close": f"{values[3]:.3f}",
            # Dukascopy is a CFD quote feed; no exchange-traded volume is used.
            "volume": "0",
        })
    return rows


def fetch_day(day: date, start: datetime, end: datetime) -> list[dict]:
    url = f"https://jetta.dukascopy.com/v1/candles/minute/XAU-USD/BID/{day.year}/{day.month}/{day.day}"
    for attempt in range(4):
        try:
            response = httpx.get(url, timeout=60, headers={"User-Agent": "KLineTrainer/0.1 gold-sync"})
            if response.status_code == 404:
                return []
            response.raise_for_status()
            return parse_day(response.json(), start, end)
        except Exception as exc:
            if attempt == 3:
                print(f"XAUUSD {day}: request failed ({exc})", flush=True)
                return []
            time.sleep(2**attempt)
    return []


def parse_args() -> argparse.Namespace:
    today = datetime.now(timezone.utc).date()
    ten_years_ago = today.replace(year=today.year - 10)
    parser = argparse.ArgumentParser(description="Import Dukascopy XAUUSD bid 1m candles into K-Line")
    parser.add_argument("--start", default=ten_years_ago.isoformat())
    parser.add_argument("--end", default=today.isoformat())
    parser.add_argument("--workers", type=int, default=6)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    start_date = date.fromisoformat(args.start)
    end_date = date.fromisoformat(args.end)
    start = datetime.combine(start_date, datetime.min.time())
    end = datetime.combine(end_date, datetime.max.time())
    days = [start_date + timedelta(days=index) for index in range((end_date - start_date).days + 1)]
    db = SessionLocal()
    total = 0
    completed = 0
    pending: list[dict] = []
    try:
        common.normalize_and_deduplicate(db, SYMBOL)
        print(f"== XAUUSD Dukascopy BID 1m: {start_date} -> {end_date} UTC ==", flush=True)
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
            futures = [executor.submit(fetch_day, day, start, end) for day in days]
            for future in as_completed(futures):
                rows = future.result()
                pending.extend(rows)
                completed += 1
                if len(pending) >= 5000:
                    common.upsert_candles(db, pending)
                    total += len(pending)
                    pending.clear()
                if completed % 50 == 0 or completed == len(days):
                    print(f"XAUUSD: downloaded {completed:,}/{len(days):,} days, imported {total + len(pending):,} candles", flush=True)
        if pending:
            common.upsert_candles(db, pending)
            total += len(pending)
        db.execute(common.delete(common.Candle).where(common.Candle.symbol == SYMBOL, common.Candle.source == "demo"))
        db.commit()
        print(f"XAUUSD: imported/upserted {total:,} quote candles", flush=True)
        common.rebuild_derived(db, SYMBOL)
        common.update_range(db, SYMBOL)
    finally:
        db.close()


if __name__ == "__main__":
    main()
