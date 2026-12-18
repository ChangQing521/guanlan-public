"""Browser UI smoke against local frontend + API."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="kline-ui-"))
os.environ["KLINE_DATA_DIR"] = str(TMP)

# Seed API data via TestClient first
sys.path.insert(0, str(ROOT / "backend"))
from datetime import datetime, timedelta  # noqa: E402

from app.migrations import upgrade_database  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Candle  # noqa: E402
from app.services.market_data import seed_instruments  # noqa: E402

upgrade_database()
db = SessionLocal()
try:
    seed_instruments(db)
    price = 100000.0
    start = datetime(2025, 1, 1)
    for i in range(300):
        ts = start + timedelta(hours=i)
        o, c = price, price + (15 if i % 2 else -10)
        db.add(Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1h",
                      timestamp_utc=ts, open=str(o), high=str(max(o, c) + 5), low=str(min(o, c) - 5),
                      close=str(c), volume="1"))
        db.add(Candle(symbol="BTCUSDT", market_type="crypto-perp", source="binance-futures", timeframe="1m",
                      timestamp_utc=ts, open=str(o), high=str(max(o, c) + 5), low=str(min(o, c) - 5),
                      close=str(c), volume="1"))
        price = c
    db.commit()
finally:
    db.close()

api_proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8899"],
    cwd=str(ROOT / "backend"),
    env={**os.environ, "KLINE_DATA_DIR": str(TMP)},
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
web_proc = subprocess.Popen(
    ["npm", "run", "preview", "--", "--host", "127.0.0.1", "--port", "4173"],
    cwd=str(ROOT / "frontend"),
    shell=True,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
time.sleep(5)

from playwright.sync_api import sync_playwright  # noqa: E402

checks = []


def check(name: str, ok: bool, detail: str = ""):
    checks.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


try:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto("http://127.0.0.1:4173", wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(1500)

        # Lobby loads without slogan
        body = page.inner_text("body")
        check("lobby loads", "训练大厅" in body or "观澜" in body, body[:80].replace("\n", " "))
        check("no slogan claim", "留给自己" not in body and "下一根 K 线" not in body, "")
        check("has training CTA", "开始训练" in body, "")

        # Command palette
        page.keyboard.press("Control+k")
        page.wait_for_timeout(400)
        check("command palette opens", page.locator(".cmdk").count() > 0, "")
        page.keyboard.press("Escape")

        # Sidebar collapse
        toggle = page.locator(".sidebar-toggle")
        if toggle.count():
            toggle.click()
            page.wait_for_timeout(200)
            check("sidebar collapsible", page.locator(".prototype-app.sidebar-collapsed").count() > 0, "")
            toggle.click()

        # Status bar
        check("status bar shortcuts", "命令面板" in page.inner_text("body"), "")

        # Start training via API from page... use fetch through evaluate
        result = page.evaluate(
            """async () => {
              const res = await fetch('/api/training-sessions', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({symbol:'BTCUSDT', timeframe:'1h', mode:'free', initial_equity:'1000', leverage:10, hide_symbol:false, hide_date:false, start_time:'2025-01-02T00:00:00'})
              })
              return {status: res.status, body: await res.json()}
            }"""
        )
        check("create session via browser fetch", result["status"] == 200 and result["body"].get("id"), str(result)[:120])

        # Reload app should show resume banner if session running
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(1500)
        body = page.inner_text("body")
        check("resume banner on reload", "未完成的训练" in body or "继续训练" in body, body[body.find("训练"):body.find("训练")+80] if "训练" in body else "")

        # Click resume if present
        resume = page.get_by_role("button", name="继续训练")
        if resume.count():
            resume.first.click()
            page.wait_for_timeout(1200)
            body = page.inner_text("body")
            check("resume opens workbench", "结束训练" in body or "下一根" in body, body[:60].replace("\n", " "))
            check("workbench timeline present", page.locator(".timeline-bar").count() > 0, "")
            check("speed segment present", page.locator(".speed-segment").count() > 0, "")
            check("sticky risk bar", page.locator(".trade-risk-sticky").count() > 0, "")
        else:
            check("resume opens workbench", False, "resume button not found")

        browser.close()
finally:
    api_proc.terminate()
    web_proc.terminate()

passed = sum(1 for _, ok, _ in checks if ok)
failed = sum(1 for _, ok, _ in checks if not ok)
print(f"\n==== UI SUMMARY ====\nPASS={passed} FAIL={failed} TOTAL={len(checks)}")
sys.exit(1 if failed else 0)
