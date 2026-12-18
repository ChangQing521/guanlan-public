"""End-to-end functional smoke for K-Line trainer (TestClient + seeded candles)."""
from __future__ import annotations

import os
import sys
import tempfile
import traceback
from datetime import datetime, timedelta
from pathlib import Path

# Isolate data dir before app import
TMP = Path(tempfile.mkdtemp(prefix="kline-func-"))
os.environ["KLINE_DATA_DIR"] = str(TMP)
os.environ["KLINE_API_KEY"] = ""  # auth off for local functional run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Candle, Instrument  # noqa: E402
from app.services.market_data import seed_instruments  # noqa: E402

results: list[tuple[str, str, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, "PASS" if ok else "FAIL", detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def seed_candles(symbol: str = "BTCUSDT", n: int = 400) -> None:
    from app.migrations import upgrade_database

    upgrade_database()
    db = SessionLocal()
    try:
        seed_instruments(db)
        start = datetime(2025, 1, 1)
        price = 100000.0
        for i in range(n):
            ts = start + timedelta(hours=i)
            o = price
            c = price + (20 if i % 3 else -15)
            h = max(o, c) + 10
            low = min(o, c) - 10
            db.add(
                Candle(
                    symbol=symbol,
                    market_type="crypto-perp",
                    source="binance-futures",
                    timeframe="1h",
                    timestamp_utc=ts,
                    open=f"{o:.2f}",
                    high=f"{h:.2f}",
                    low=f"{low:.2f}",
                    close=f"{c:.2f}",
                    volume="10",
                )
            )
            # 1m skeleton for fills (one per hour open)
            db.add(
                Candle(
                    symbol=symbol,
                    market_type="crypto-perp",
                    source="binance-futures",
                    timeframe="1m",
                    timestamp_utc=ts,
                    open=f"{o:.2f}",
                    high=f"{h:.2f}",
                    low=f"{low:.2f}",
                    close=f"{c:.2f}",
                    volume="1",
                )
            )
            price = c
        db.commit()
    finally:
        db.close()


def main() -> int:
    seed_candles()
    client = TestClient(app)

    # Health
    r = client.get("/api/health")
    record("health", r.status_code == 200 and r.json().get("status") in {"ok", "warning"}, r.text[:120])

    # Instruments
    r = client.get("/api/instruments")
    record("instruments", r.status_code == 200 and len(r.json()) >= 1, str(r.json()[0]["symbol"]) if r.status_code == 200 else r.text[:120])

    # Settings
    r = client.put("/api/settings", json={"timezone": "Asia/Shanghai", "theme": "dark", "default_equity": "2000", "proxy_port": 7897})
    record("settings update", r.status_code == 200, r.text[:120])

    # Create training
    r = client.post(
        "/api/training-sessions",
        json={
            "symbol": "BTCUSDT",
            "timeframe": "1h",
            "mode": "free",
            "initial_equity": "1000",
            "leverage": 10,
            "hide_symbol": False,
            "hide_date": False,
            "start_time": "2025-01-02T00:00:00",
        },
    )
    if r.status_code != 200:
        record("create session", False, r.text[:300])
        return 1
    session = r.json()
    sid = session["id"]
    record("create session", True, f"id={sid} candles={len(session['candles'])} cursor={session['cursor']}")

    # Advance with expected_cursor
    r = client.post(f"/api/training-sessions/{sid}/advance", json={"expected_cursor": session["cursor"]})
    ok = r.status_code == 200 and r.json()["cursor"] == session["cursor"] + 1
    record("advance + CAS", ok, f"status={r.status_code} cursor={r.json().get('cursor') if r.status_code==200 else r.text[:120]}")

    # Stale advance must fail
    r = client.post(f"/api/training-sessions/{sid}/advance", json={"expected_cursor": 1})
    record("stale advance rejected", r.status_code in (400, 409), f"status={r.status_code}")

    # Place order
    s = client.get(f"/api/training-sessions/{sid}").json()
    price = s["last_price"]
    r = client.post(
        f"/api/training-sessions/{sid}/orders",
        json={
            "side": "long",
            "quantity": "0.01",
            "leverage": 10,
            "stop_loss": f"{price * 0.98:.2f}",
            "take_profit": f"{price * 1.02:.2f}",
            "risk_percent": "1",
            "plan": "func-test plan",
            "idempotency_key": "func-order-1",
            "expected_cursor": s["cursor"],
        },
    )
    ok = r.status_code == 200 and r.json().get("position") and r.json()["position"].get("side") == "long"
    record("place long order", ok, r.text[:200] if not ok else f"qty={r.json()['position']['quantity']}")

    # Idempotent replay
    r2 = client.post(
        f"/api/training-sessions/{sid}/orders",
        json={
            "side": "long",
            "quantity": "0.01",
            "leverage": 10,
            "stop_loss": f"{price * 0.98:.2f}",
            "take_profit": f"{price * 1.02:.2f}",
            "risk_percent": "1",
            "plan": "func-test plan",
            "idempotency_key": "func-order-1",
        },
    )
    s2 = client.get(f"/api/training-sessions/{sid}").json()
    opens = [o for o in s2["orders"] if o["side"] == "long"]
    record("order idempotent", r2.status_code == 200 and len(opens) == 1, f"opens={len(opens)}")

    # Advance a few bars (stop/TP path)
    for _ in range(3):
        cur = client.get(f"/api/training-sessions/{sid}").json()
        client.post(f"/api/training-sessions/{sid}/advance", json={"expected_cursor": cur["cursor"]})

    # Update risk
    s = client.get(f"/api/training-sessions/{sid}").json()
    if s.get("position") and s["position"].get("side"):
        r = client.put(
            f"/api/training-sessions/{sid}/risk-orders",
            json={"stop_loss": f"{price * 0.97:.2f}", "take_profit": f"{price * 1.03:.2f}"},
        )
        record("update SL/TP", r.status_code == 200, r.text[:120])
    else:
        record("update SL/TP", True, "position already closed by stop/TP")

    # Close position if open
    s = client.get(f"/api/training-sessions/{sid}").json()
    if s.get("position") and s["position"].get("side"):
        r = client.post(f"/api/training-sessions/{sid}/positions/close", json={"side": "close", "quantity": "1"})
        record("close position", r.status_code == 200, r.text[:120])
    else:
        record("close position", True, "already flat")

    # Complete + report
    r = client.post(f"/api/training-sessions/{sid}/complete")
    ok = r.status_code == 200 and "report" in r.json()
    record("complete session", ok, r.text[:150])
    if ok:
        rep = r.json()["report"]
        record("report metrics", "return_pct" in rep and "orders" in rep, f"return={rep.get('return_pct')} trades={rep.get('trade_count')}")

    # Blind session identity hidden
    r = client.post(
        "/api/training-sessions",
        json={"symbol": "BTCUSDT", "random_symbol": False, "timeframe": "1h", "mode": "blind", "initial_equity": "1000", "leverage": 10, "hide_symbol": True, "hide_date": True, "start_time": "2025-01-03T00:00:00"},
    )
    if r.status_code == 200:
        body = r.json()
        record("blind hides symbol", body["symbol"] == "TRAINING" and body.get("actual_symbol") is None, f"symbol={body['symbol']}")
        # Refresh safety: GET keeps session
        sid2 = body["id"]
        g = client.get(f"/api/training-sessions/{sid2}")
        record("session reload after 'refresh'", g.status_code == 200 and g.json()["status"] == "running", g.json().get("status", ""))
    else:
        record("blind hides symbol", False, r.text[:200])

    # Statistics
    r = client.get("/api/statistics/summary")
    record("statistics summary", r.status_code == 200 and "training_count" in r.json(), r.text[:120])

    # Backup create/list/download/restore
    r = client.post("/api/backups")
    if r.status_code == 200:
        fn = r.json()["filename"]
        record("create backup", True, fn)
        r = client.get("/api/backups")
        record("list backups", r.status_code == 200 and any(x["filename"] == fn for x in r.json()), "")
        r = client.get(f"/api/backups/{fn}/download")
        record("download backup", r.status_code == 200 and len(r.content) > 100, f"bytes={len(r.content)}")
        r = client.post("/api/backups/restore", json={"filename": fn, "confirm": True})
        record("restore backup", r.status_code == 200 and r.json().get("restored") is True, r.text[:150])
    else:
        record("create backup", False, r.text[:200])

    # Gold CSV import should NOT wipe dukascopy
    db = SessionLocal()
    try:
        db.add(
            Candle(
                symbol="XAUUSD",
                market_type="gold-cfd",
                source="dukascopy-xauusd-bid",
                timeframe="1m",
                timestamp_utc=datetime(2025, 6, 2, 8, 0),
                open="2650",
                high="2651",
                low="2649",
                close="2650.5",
                volume="1",
            )
        )
        db.commit()
    finally:
        db.close()
    csv_path = TMP / "gold.csv"
    csv_path.write_text("timestamp,open,high,low,close,volume\n2025-06-02T09:00:00Z,2650,2652,2649,2651,10\n", encoding="utf-8")
    with csv_path.open("rb") as fh:
        r = client.post("/api/market-data/gold/import", files={"file": ("gold.csv", fh, "text/csv")})
    record("gold csv import", r.status_code == 200 and r.json().get("imported", 0) >= 1, r.text[:150])
    db = SessionLocal()
    try:
        duk = db.query(Candle).filter(Candle.symbol == "XAUUSD", Candle.source == "dukascopy-xauusd-bid").count()
        csv_n = db.query(Candle).filter(Candle.symbol == "XAUUSD", Candle.source == "csv").count()
        record("dukascopy survives csv import", duk >= 1, f"dukascopy={duk} csv={csv_n}")
    finally:
        db.close()

    # Gaps endpoint
    r = client.get("/api/market-data/gaps", params={"symbol": "BTCUSDT", "timeframe": "1h"})
    record("market gaps", r.status_code == 200, r.text[:120])

    # Auth: when key set, GET protected
    os.environ["KLINE_API_KEY"] = "test-secret"
    try:
        r = client.get("/api/instruments")
        record("auth blocks GET without key", r.status_code == 401, f"status={r.status_code}")
        r = client.get("/api/instruments", headers={"X-API-Key": "test-secret"})
        record("auth allows GET with key", r.status_code == 200, f"status={r.status_code}")
        r = client.get("/api/health")
        record("health stays public", r.status_code == 200, f"status={r.status_code}")
    finally:
        os.environ["KLINE_API_KEY"] = ""

    # Timeframe switch before trades — open a fresh session
    r = client.post(
        "/api/training-sessions",
        json={"symbol": "BTCUSDT", "timeframe": "1h", "mode": "free", "initial_equity": "1000", "leverage": 10, "start_time": "2025-01-05T00:00:00"},
    )
    if r.status_code == 200:
        sid3 = r.json()["id"]
        r = client.post(f"/api/training-sessions/{sid3}/timeframe", json={"timeframe": "1h"})
        # switching to same timeframe ok
        record("timeframe no-op", r.status_code == 200, r.text[:100])
        # switch to 1m should not leak future if data exists
        r = client.post(f"/api/training-sessions/{sid3}/timeframe", json={"timeframe": "1m"})
        record("timeframe switch", r.status_code in (200, 400), f"status={r.status_code} {r.text[:120]}")
    else:
        record("timeframe switch", False, r.text[:200])

    passed = sum(1 for _, s, _ in results if s == "PASS")
    failed = sum(1 for _, s, _ in results if s == "FAIL")
    print("\n==== SUMMARY ====")
    print(f"PASS={passed} FAIL={failed} TOTAL={len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        traceback.print_exc()
        raise SystemExit(2)
