from __future__ import annotations

import hmac
import json
import logging
import os
import random
import tempfile
import threading
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, ORJSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from .db import DATA_DIR, SessionLocal, engine, get_db
from .migrations import upgrade_database
from .models import AppSetting, Candle, DataRange, Instrument, MarketJob, TradeNote, TrainingSession
from .schemas import AdvanceRequest, BackupRestore, ClosePositionRequest, CryptoSyncRequest, GapRepairRequest, NoteCreate, OrderCreate, RiskOrderUpdate, SettingsUpdate, TimeframeSwitch, TrainingCheckpoint, TrainingCreate
from .services.backup import create_backup, get_backup_path, list_backups, restore_backup, system_health
from .services.engine import MIN_REQUIRED_CANDLES, add_note, advance, complete_session, create_session, delete_all_sessions, delete_session, place_order, random_training_start_time, report, session_payload, switch_timeframe, trade_snapshot, update_risk
from .services.jobs import create_sync_job, find_active_sync, job_payload, run_crypto_sync_job
from .services.market_data import DERIVED_SOURCE, TIMEFRAME_MINUTES, ensure_binance_instrument, fetch_binance_exchange_info, import_gold_csv, read_candles, rebuild_derived_frames, seed_instruments, sync_proxy_url
from .services.market_validator import gold_market_closed, validate_candles

logger = logging.getLogger("kline.api")

# Optional shared secret. Empty env skips auth (local development).
# Read at request time so tests and reload pick up env changes.


def _configured_api_key() -> str:
    return os.getenv("KLINE_API_KEY", "").strip()
# Explicit start/end spans wider than this are rejected for sync/repair jobs.
MAX_SPAN_DAYS = 366
CHECKPOINT_MAX_BYTES = 256 * 1024
GOLD_IMPORT_MAX_BYTES = 50 * 1024 * 1024
# Process-level lock so concurrent restore requests fail fast with 409.
_restore_lock = threading.Lock()
_restore_in_progress = False
# Sync FastAPI endpoints run in a thread pool. Stripe session mutations so two
# tabs cannot close/advance/complete the same ledger from stale ORM state.
_session_locks = tuple(threading.RLock() for _ in range(64))


def _session_lock(session_id: str) -> threading.RLock:
    return _session_locks[zlib.crc32(session_id.encode("utf-8")) % len(_session_locks)]


MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
HEALTH_PATHS = {"/api/health", "/api/system/health"}
# Unauthenticated when a key is configured: only health probes.
PUBLIC_PATHS = HEALTH_PATHS


async def require_api_key(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    authorization: str | None = Header(default=None),
) -> None:
    """Shared-secret gate for /api routes when KLINE_API_KEY is set.

    Local development leaves KLINE_API_KEY empty (auth disabled).
    When set, ALL /api routes except health require X-API-Key or Bearer —
    including GET, so backup downloads and training reports cannot leak.
    """
    expected = _configured_api_key()
    if not expected:
        return
    path = request.url.path
    if not path.startswith("/api/"):
        return
    if path in PUBLIC_PATHS:
        return
    provided = x_api_key
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="缺少或无效的 API Key")


app = FastAPI(
    title="K-Line Trainer API",
    version="0.1.0",
    default_response_class=ORJSONResponse,
    dependencies=[Depends(require_api_key)],
)
cors_origins = [item.strip() for item in os.getenv(
    "KLINE_CORS_ORIGINS",
    "http://localhost:3410,http://127.0.0.1:3410,http://localhost:3333,http://127.0.0.1:3333",
).split(",") if item.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
DEFAULT_SETTINGS = {"timezone": "Asia/Shanghai", "theme": "dark", "default_equity": "1000", "proxy_port": "7897"}


def configured_proxy(db: Session) -> str | None:
    value = db.get(AppSetting, "proxy_port")
    try:
        port = int(value.value) if value else 7897
    except (TypeError, ValueError):
        port = 7897
    return sync_proxy_url(port)


def _derived_frames_ready(db: Session) -> bool:
    for symbol in ("BTCUSDT", "ETHUSDT", "XAUUSD"):
        minute_exists = db.scalar(select(Candle.id).where(Candle.symbol == symbol, Candle.timeframe == "1m").limit(1))
        if minute_exists and any(not db.scalar(select(Candle.id).where(Candle.symbol == symbol, Candle.timeframe == timeframe).limit(1)) for timeframe in ("5m", "15m", "1h", "4h", "1d")):
            return False
    return True


def _actual_gap_segments(symbol: str, previous: datetime, current: datetime, interval_minutes: int) -> list[dict]:
    """Remove scheduled gold-market closures from the user-facing gap list."""
    step = timedelta(minutes=interval_minutes)
    if symbol != "XAUUSD":
        missing_count = max(0, int((current - previous).total_seconds() // step.total_seconds()) - 1)
        return [{"start": (previous + step).isoformat(), "end": (current - step).isoformat(), "missing_count": missing_count}] if missing_count else []
    segments: list[dict] = []
    cursor = previous + step
    open_start: datetime | None = None
    open_count = 0
    while cursor < current:
        if gold_market_closed(cursor):
            if open_start is not None:
                segments.append({"start": open_start.isoformat(), "end": (cursor - step).isoformat(), "missing_count": open_count})
                open_start, open_count = None, 0
        else:
            open_start = open_start or cursor
            open_count += 1
        cursor += step
    if open_start is not None:
        segments.append({"start": open_start.isoformat(), "end": (current - step).isoformat(), "missing_count": open_count})
    return segments


def _pre_upgrade_sqlite_backup() -> None:
    """Best-effort local snapshot before schema upgrade. Failures are logged only."""
    database = DATA_DIR / "app.db"
    if not database.exists():
        return
    try:
        from .services.backup import backup_dir, _snapshot_database

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = backup_dir(DATA_DIR) / f"app.db.pre-upgrade-{stamp}"
        _snapshot_database(database, target)
        logger.info("Alembic 升级前已创建 SQLite 快照：%s", target.name)
    except Exception:
        logger.exception("Alembic 升级前创建 SQLite 快照失败（继续升级）")


@app.on_event("startup")
def startup() -> None:
    try:
        _pre_upgrade_sqlite_backup()
        upgrade_database()
    except Exception:
        logger.exception(
            "数据库迁移 (alembic upgrade head) 失败，服务无法安全启动。"
            "请检查 backend/alembic.ini、migrations/ 与 KLINE_DATA_DIR 后重试。"
        )
        raise
    db = SessionLocal()
    try:
        interrupted_jobs = db.scalars(select(MarketJob).where(MarketJob.status.in_(["queued", "running", "cancelling"]))).all()
        for job in interrupted_jobs:
            job.status = "failed"
            job.message = "服务重启中断了同步任务；已写入的数据会在下次同步时从断点继续。"
            job.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
        seed_instruments(db)
        if not _derived_frames_ready(db):
            try:
                rebuild_derived_frames(db)
            except OperationalError as exc:
                # Derived bars are a repairable cache. Another local process
                # may briefly own SQLite during startup; keep the API usable
                # and let the next sync/import rebuild the missing frames.
                db.rollback()
                logger.warning("启动时派生周期重建被 SQLite 锁阻塞，已跳过：%s", exc)
        for key, value in DEFAULT_SETTINGS.items():
            if db.get(AppSetting, key) is None:
                db.add(AppSetting(key=key, value=value))
        db.commit()
    finally:
        db.close()


@app.exception_handler(ValueError)
async def value_error_handler(_, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        database_ok = True
    except Exception:
        database_ok = False
    return {"status": "ok" if database_ok else "degraded", "service": "kline-api", "version": app.version, "database": database_ok}


@app.get("/api/system/health")
def system_health_endpoint(db: Session = Depends(get_db)):
    try:
        db.execute(select(func.count(Instrument.symbol))).scalar_one()
        database_ok = True
    except Exception:
        database_ok = False
    return system_health(DATA_DIR, database_ok=database_ok)


@app.get("/api/backups")
def backups():
    return list_backups(DATA_DIR)


@app.post("/api/backups")
def backup_create():
    return create_backup(DATA_DIR)


@app.get("/api/backups/{filename}/download")
def backup_download(filename: str):
    try:
        path = get_backup_path(DATA_DIR, filename)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return FileResponse(path, media_type="application/zip", filename=path.name)


@app.post("/api/backups/restore")
def backup_restore(payload: BackupRestore):
    global _restore_in_progress
    if not payload.confirm:
        raise HTTPException(400, "恢复备份会替换当前 SQLite 数据库，请确认后再执行")
    if not _restore_lock.acquire(blocking=False):
        raise HTTPException(409, "已有恢复操作正在进行中，请稍后再试")
    try:
        if _restore_in_progress:
            raise HTTPException(409, "已有恢复操作正在进行中，请稍后再试")
        _restore_in_progress = True
        active_db = SessionLocal()
        try:
            active_job = active_db.scalar(select(MarketJob.id).where(MarketJob.status.in_(["queued", "running", "cancelling"])).limit(1))
        finally:
            active_db.close()
        if active_job:
            raise HTTPException(409, "行情同步仍在运行，请停止任务后再恢复备份")
        engine.dispose()
        result = restore_backup(DATA_DIR, payload.filename)
        try:
            upgrade_database()
        except Exception as exc:
            safety_name = result.get("safety_database")
            safety_path = DATA_DIR / safety_name if safety_name else None
            if safety_path and safety_path.exists():
                engine.dispose()
                os.replace(safety_path, DATA_DIR / "app.db")
                logger.exception("恢复后的数据库迁移失败，已回滚到恢复前快照")
            raise HTTPException(500, "备份数据库迁移失败，已回滚到恢复前状态") from exc
        return result
    except HTTPException:
        raise
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        _restore_in_progress = False
        _restore_lock.release()


@app.get("/api/instruments")
def instruments(db: Session = Depends(get_db)):
    return [{k: v for k, v in x.__dict__.items() if not k.startswith("_")} for x in db.scalars(select(Instrument).order_by(Instrument.symbol)).all()]


@app.get("/api/market-data/ranges")
def data_ranges(db: Session = Depends(get_db)):
    result = []
    rows = db.scalars(select(DataRange).order_by(DataRange.symbol)).all()
    if rows:
        # One grouped lookup for latest source per symbol instead of N+1.
        latest = (
            select(Candle.symbol.label("symbol"), func.max(Candle.timestamp_utc).label("latest_timestamp"))
            .where(Candle.timeframe == "1m")
            .group_by(Candle.symbol)
            .subquery()
        )
        source_rows = db.execute(
            select(Candle.symbol, Candle.source).join(
                latest,
                (Candle.symbol == latest.c.symbol) & (Candle.timestamp_utc == latest.c.latest_timestamp),
            ).where(Candle.timeframe == "1m")
        ).all()
        latest_source: dict[str, str] = {}
        for symbol, source in source_rows:
            if symbol not in latest_source:
                latest_source[symbol] = source
        for item in rows:
            source = latest_source.get(item.symbol, "unknown")
            result.append({"id": item.id, "symbol": item.symbol, "timeframe": item.timeframe, "start": item.start_utc.isoformat(), "end": item.end_utc.isoformat(), "count": item.candle_count, "quality": item.quality, "source": source or "unknown"})
    return result


@app.get("/api/market-data/validate")
def validate_market_data(symbol: str | None = None, timeframe: str = "1m", limit: int = Query(default=50000, ge=1, le=200000), db: Session = Depends(get_db)):
    if timeframe not in TIMEFRAME_MINUTES:
        raise HTTPException(400, f"不支持的周期：{timeframe}")
    query = select(Candle).where(Candle.timeframe == timeframe).order_by(Candle.symbol, Candle.timestamp_utc).limit(limit)
    if symbol:
        query = query.where(Candle.symbol == symbol)
    rows = list(db.scalars(query).all())
    by_symbol: dict[str, list[Candle]] = {}
    for row in rows:
        by_symbol.setdefault(row.symbol, []).append(row)
    issues = []
    for item_symbol, item_rows in by_symbol.items():
        issues.extend({**issue.as_dict(), "symbol": item_symbol} for issue in validate_candles(item_rows, timeframe))
    return {"symbol": symbol, "timeframe": timeframe, "checked": len(rows), "issues": issues[:500], "total_issues": len(issues), "status": "warning" if issues else "ok"}


@app.post("/api/market-data/crypto/sync", status_code=202)
def crypto_sync(payload: CryptoSyncRequest, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    payload.symbol = payload.symbol.upper()
    try:
        exchange_symbols = fetch_binance_exchange_info(configured_proxy(db))
    except Exception as exc:
        raise HTTPException(502, f"无法读取 Binance 永续合约列表：{exc}") from exc
    metadata = next((item for item in exchange_symbols if item.get("symbol") == payload.symbol), None)
    if metadata is None:
        raise HTTPException(400, f"{payload.symbol} 不是 Binance 当前可交易的永续合约")
    ensure_binance_instrument(db, payload.symbol, metadata)
    db.commit()
    end_time = payload.end_time or datetime.now(timezone.utc)
    start_time = payload.start_time or (end_time - timedelta(days=payload.days))
    if end_time.tzinfo is None:
        end_time = end_time.replace(tzinfo=timezone.utc)
    else:
        end_time = end_time.astimezone(timezone.utc)
    if start_time.tzinfo is None:
        start_time = start_time.replace(tzinfo=timezone.utc)
    else:
        start_time = start_time.astimezone(timezone.utc)
    if payload.start_time is not None or payload.end_time is not None:
        span_days = (end_time - start_time).total_seconds() / 86400
        if span_days > MAX_SPAN_DAYS:
            raise HTTPException(400, f"同步时间跨度不能超过 {MAX_SPAN_DAYS} 天")
    # 1m volume is far denser; hard-cap even when the client only passed ``days``.
    if payload.timeframe == "1m":
        span_days = (end_time - start_time).total_seconds() / 86400
        if span_days > 400:
            raise HTTPException(400, "1m 同步时间跨度不能超过 400 天，请缩小时间范围或改用更高周期")
    active = find_active_sync(db, payload.symbol)
    if active:
        return job_payload(active)
    explicit_range = payload.start_time is not None or payload.end_time is not None
    latest_saved = db.scalar(select(Candle.timestamp_utc).where(Candle.symbol == payload.symbol, Candle.timeframe == payload.timeframe, Candle.source == "binance-futures").order_by(Candle.timestamp_utc.desc()).limit(1))
    if latest_saved and not explicit_range:
        resume_from = latest_saved.replace(tzinfo=timezone.utc) + timedelta(minutes=TIMEFRAME_MINUTES[payload.timeframe])
        if resume_from > start_time:
            start_time = resume_from
    interval_seconds = TIMEFRAME_MINUTES[payload.timeframe] * 60
    total_candles = max(0, int((end_time - start_time).total_seconds() // interval_seconds) + 1)
    chunks_total = (total_candles + 1499) // 1500 if total_candles else 0
    proxy_url = configured_proxy(db)
    job, created = create_sync_job(db, payload.symbol, payload.timeframe, start_time, end_time, proxy_url, total_candles, chunks_total)
    if not created:
        return job_payload(job)
    if start_time > end_time:
        job.status = "completed"
        job.progress = 100
        job.message = f"行情已是最新，无需重复下载（代理：{proxy_url or '未启用'}）。"
        job.result_json = json.dumps({"source": "binance-futures", "status": "up-to-date", "inserted": 0}, ensure_ascii=False)
        job.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
        db.refresh(job)
        return job_payload(job)
    job.message = f"断点续传：从 {start_time.astimezone(timezone.utc):%Y-%m-%d %H:%M} UTC 继续同步…"
    db.commit()
    background_tasks.add_task(run_crypto_sync_job, job.id, payload.symbol, payload.timeframe, start_time, end_time)
    return job_payload(job)


@app.get("/api/market-data/binance/symbols")
def binance_symbols(db: Session = Depends(get_db)):
    try:
        symbols = fetch_binance_exchange_info(configured_proxy(db))
    except Exception as exc:
        raise HTTPException(502, f"无法读取 Binance 永续合约列表：{exc}") from exc
    return [{"symbol": item.get("symbol"), "base_asset": item.get("baseAsset"), "quote_asset": item.get("quoteAsset"), "contract_type": item.get("contractType"), "status": item.get("status"), "display_name": f"{item.get('baseAsset', item.get('symbol'))} Perpetual"} for item in symbols]


@app.post("/api/market-data/jobs/{job_id}/cancel")
def market_job_cancel(job_id: str, db: Session = Depends(get_db)):
    job = db.get(MarketJob, job_id)
    if not job:
        raise HTTPException(404, "行情任务不存在")
    if job.status in {"queued", "running", "cancelling"}:
        job.status = "cancelling"
        job.message = "正在停止同步；当前请求结束后停止，已写入数据会保留。"
        db.commit()
        db.refresh(job)
    return job_payload(job)


@app.get("/api/market-data/jobs/active")
def market_active_job(symbol: str | None = None, db: Session = Depends(get_db)):
    """Restore an in-flight sync card after the frontend is refreshed."""
    if symbol:
        job = find_active_sync(db, symbol.upper())
    else:
        job = db.scalar(select(MarketJob).where(MarketJob.status.in_(["queued", "running", "cancelling"])).order_by(MarketJob.created_at.desc()).limit(1))
    return job_payload(job) if job else None


@app.get("/api/market-data/gaps")
def market_data_gaps(symbol: str | None = None, timeframe: str = "1m", db: Session = Depends(get_db)):
    if timeframe not in TIMEFRAME_MINUTES:
        raise HTTPException(400, f"不支持的周期：{timeframe}")
    symbols = [symbol] if symbol else [item.symbol for item in db.scalars(select(Instrument).order_by(Instrument.symbol)).all()]
    interval_minutes = TIMEFRAME_MINUTES[timeframe]
    interval_seconds = interval_minutes * 60
    reports = []
    for item_symbol in symbols:
        base_filter = (Candle.symbol == item_symbol, Candle.timeframe == timeframe)
        candle_count = db.scalar(select(func.count(Candle.id)).where(*base_filter)) or 0
        first_timestamp = db.scalar(select(Candle.timestamp_utc).where(*base_filter).order_by(Candle.timestamp_utc).limit(1))
        last_timestamp = db.scalar(select(Candle.timestamp_utc).where(*base_filter).order_by(Candle.timestamp_utc.desc()).limit(1))
        if not candle_count or not first_timestamp or not last_timestamp:
            reports.append({"symbol": item_symbol, "timeframe": timeframe, "interval_minutes": interval_minutes, "status": "empty", "message": "没有可检查的行情", "start": None, "end": None, "candle_count": 0, "expected_count": 0, "missing_count": 0, "gap_count": 0, "gaps": []})
            continue
        gap_rows = db.execute(text("""
            WITH ordered AS (
                SELECT timestamp_utc, LAG(timestamp_utc) OVER (ORDER BY timestamp_utc) AS previous_timestamp
                FROM candles
                WHERE symbol = :symbol AND timeframe = :timeframe
            )
            SELECT previous_timestamp, timestamp_utc
            FROM ordered
            WHERE previous_timestamp IS NOT NULL
              AND (strftime('%s', timestamp_utc) - strftime('%s', previous_timestamp)) > :interval_seconds
            ORDER BY timestamp_utc
            LIMIT 1000
        """), {"symbol": item_symbol, "timeframe": timeframe, "interval_seconds": interval_seconds}).all()
        gaps = []
        missing_count = 0
        gap_count = 0
        for previous_value, current_value in gap_rows:
            previous = previous_value if isinstance(previous_value, datetime) else datetime.fromisoformat(str(previous_value))
            current = current_value if isinstance(current_value, datetime) else datetime.fromisoformat(str(current_value))
            segments = _actual_gap_segments(item_symbol, previous, current, interval_minutes)
            gap_count += len(segments)
            missing_count += sum(segment["missing_count"] for segment in segments)
            gaps.extend(segments[: max(0, 100 - len(gaps))])
            if len(gaps) >= 100:
                gaps = gaps[:100]
        expected_count = candle_count + missing_count
        reports.append({"symbol": item_symbol, "timeframe": timeframe, "interval_minutes": interval_minutes, "status": "warning" if missing_count else "ok", "message": f"发现至少 {missing_count:,} 根实际缺口" if missing_count else ("未发现时间缺口（已排除市场休市时段）" if item_symbol == "XAUUSD" else "未发现时间缺口"), "start": first_timestamp.isoformat(), "end": last_timestamp.isoformat(), "candle_count": candle_count, "expected_count": expected_count, "missing_count": missing_count, "gap_count": gap_count, "gaps": gaps})
    return {"timeframe": timeframe, "reports": reports, "status": "warning" if any(item["status"] == "warning" for item in reports) else "ok"}


@app.post("/api/market-data/gaps/repair", status_code=202)
def repair_market_gap(payload: GapRepairRequest, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    symbol = payload.symbol.upper()
    if symbol == "XAUUSD" or not symbol.endswith(("USDT", "USDC")):
        raise HTTPException(400, "只有 Binance 永续合约可以自动补齐缺口")
    try:
        exchange_symbols = fetch_binance_exchange_info(configured_proxy(db))
    except Exception as exc:
        raise HTTPException(502, f"无法读取 Binance 永续合约列表：{exc}") from exc
    metadata = next((item for item in exchange_symbols if item.get("symbol") == symbol), None)
    if metadata is None:
        raise HTTPException(400, f"{symbol} 不是 Binance 当前可交易的永续合约")
    ensure_binance_instrument(db, symbol, metadata)
    start_time = payload.start_time.replace(tzinfo=timezone.utc) if payload.start_time.tzinfo is None else payload.start_time.astimezone(timezone.utc)
    end_time = payload.end_time.replace(tzinfo=timezone.utc) if payload.end_time.tzinfo is None else payload.end_time.astimezone(timezone.utc)
    if start_time > end_time:
        raise HTTPException(400, "缺口起止时间无效")
    span_days = (end_time - start_time).total_seconds() / 86400
    if span_days > MAX_SPAN_DAYS:
        raise HTTPException(400, f"缺口修复时间跨度不能超过 {MAX_SPAN_DAYS} 天")
    active = find_active_sync(db, symbol)
    if active:
        return job_payload(active)
    interval_seconds = TIMEFRAME_MINUTES[payload.timeframe] * 60
    total_candles = int((end_time - start_time).total_seconds() // interval_seconds) + 1
    db.commit()
    job, created = create_sync_job(db, symbol, payload.timeframe, start_time, end_time, configured_proxy(db), total_candles, (total_candles + 1499) // 1500)
    if not created:
        return job_payload(job)
    job.message = f"正在补齐 {symbol} 的 {payload.timeframe} 缺口…"
    db.commit()
    background_tasks.add_task(run_crypto_sync_job, job.id, symbol, payload.timeframe, start_time, end_time)
    return job_payload(job)


@app.get("/api/market-data/jobs/{job_id}")
def market_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(MarketJob, job_id)
    if not job:
        raise HTTPException(404, "行情任务不存在")
    return job_payload(job)


@app.post("/api/market-data/gold/import")
async def gold_import(
    file: UploadFile = File(...),
    timezone_name: str = Query(default="UTC", max_length=64),
    db: Session = Depends(get_db),
):
    """Upload a gold OHLC CSV and store it as 1m candles plus derived frames."""
    filename = file.filename or ""
    if not filename.lower().endswith(".csv"):
        raise HTTPException(400, "只支持 .csv 文件")
    raw = await file.read(GOLD_IMPORT_MAX_BYTES + 1)
    if len(raw) > GOLD_IMPORT_MAX_BYTES:
        raise HTTPException(413, f"CSV 文件超过 {GOLD_IMPORT_MAX_BYTES // (1024 * 1024)}MB 限制")
    if not raw:
        raise HTTPException(400, "上传文件为空")
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".csv", prefix="kline-gold-") as handle:
            handle.write(raw)
            temp_path = Path(handle.name)
        result = import_gold_csv(db, temp_path, timezone_name=timezone_name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        # Includes unknown IANA timezones (ZoneInfoNotFoundError) on hosts without tzdata.
        message = str(exc) or exc.__class__.__name__
        logger.warning("黄金 CSV 导入失败：%s", message)
        raise HTTPException(400, f"黄金 CSV 导入失败：{message}") from exc
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink(missing_ok=True)
    return {"symbol": "XAUUSD", "imported": result.get("imported", 0), "errors": result.get("errors", []), "total_errors": result.get("total_errors", 0)}


@app.post("/api/training-sessions")
def training_create(payload: TrainingCreate, db: Session = Depends(get_db)):
    if payload.random_symbol:
        # Random training needs enough room for warm-up plus the normal 1,000-step run.
        minimum = max(MIN_REQUIRED_CANDLES[payload.timeframe], 1201)
        candidates = db.execute(select(Candle.symbol).join(Instrument, Instrument.symbol == Candle.symbol).where(Instrument.market_type == "crypto-perp", Candle.timeframe == payload.timeframe, Candle.source.in_(("binance-futures", DERIVED_SOURCE))).group_by(Candle.symbol).having(func.count(Candle.id) >= minimum)).scalars().all()
        if not candidates:
            raise HTTPException(400, "没有足够真实行情的永续合约，请先在行情数据管理中同步数据")
        symbol = random.choice(list(candidates))
        payload = payload.model_copy(update={"symbol": symbol, "random_symbol": False})
    else:
        payload = payload.model_copy(update={"symbol": payload.symbol.upper()})
    if payload.start_time is None:
        previous = db.scalar(select(TrainingSession).where(TrainingSession.symbol == payload.symbol, TrainingSession.timeframe == payload.timeframe).order_by(TrainingSession.updated_at.desc()).limit(1))
        excluded_year = previous.training_start_utc.year if previous and previous.training_start_utc else None
        start_time = random_training_start_time(db, payload.symbol, payload.timeframe, exclude_year=excluded_year)
        if start_time is not None:
            payload = payload.model_copy(update={"start_time": start_time})
    return session_payload(db, create_session(db, payload))


@app.get("/api/training-sessions")
def training_list(limit: int = Query(default=200, ge=1, le=2000), db: Session = Depends(get_db)):
    sessions = db.scalars(select(TrainingSession).order_by(TrainingSession.updated_at.desc()).limit(limit)).all()
    return [{"id": x.id, "symbol": "TRAINING" if x.hidden_symbol and x.status != "completed" else x.symbol, "timeframe": x.timeframe, "mode": x.mode, "status": x.status, "cursor": x.cursor, "max_steps": x.max_steps, "started_at": x.started_at.isoformat() if x.started_at else None, "updated_at": x.updated_at.isoformat()} for x in sessions]


@app.delete("/api/training-sessions")
def training_delete_all(confirm: bool = Query(default=False), db: Session = Depends(get_db)):
    if not confirm:
        raise HTTPException(400, "删除全部训练记录是危险操作，请传入 confirm=true 确认")
    return delete_all_sessions(db)


@app.get("/api/training-sessions/{session_id}")
def training_get(session_id: str, db: Session = Depends(get_db)):
    session = db.get(TrainingSession, session_id)
    if not session:
        raise HTTPException(404, "训练不存在")
    return session_payload(db, session, full=session.status == "completed")


@app.delete("/api/training-sessions/{session_id}")
def training_delete(session_id: str, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        delete_session(db, session)
    return {"id": session_id}


@app.post("/api/training-sessions/{session_id}/advance")
def training_advance(session_id: str, payload: AdvanceRequest | None = None, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        expected = payload.expected_cursor if payload else None
        try:
            return advance(db, session, expected_cursor=expected)
        except ValueError as exc:
            raise HTTPException(409 if "游标" in str(exc) else 400, str(exc)) from exc


@app.post("/api/training-sessions/{session_id}/pause")
def training_pause(session_id: str, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        if session.status not in {"running", "paused"}:
            raise HTTPException(400, "训练已结束，不能切换暂停状态")
        session.status = "paused" if session.status == "running" else "running"
        db.commit()
        return session_payload(db, session, delta_rows=[])


@app.post("/api/training-sessions/{session_id}/timeframe")
def training_timeframe(session_id: str, payload: TimeframeSwitch, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        return switch_timeframe(db, session, payload.timeframe)


@app.post("/api/training-sessions/{session_id}/complete")
def training_complete(session_id: str, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        return complete_session(db, session)


@app.post("/api/training-sessions/{session_id}/abandon")
def training_abandon(session_id: str, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        if session.status not in {"running", "paused"}:
            raise HTTPException(400, "训练已结束")
        session.status = "abandoned"
        db.commit()
        return session_payload(db, session, delta_rows=[])


@app.post("/api/training-sessions/{session_id}/orders")
def training_order(session_id: str, payload: OrderCreate, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        try:
            return place_order(db, session, payload)
        except ValueError as exc:
            raise HTTPException(409 if "游标" in str(exc) or "不一致" in str(exc) else 400, str(exc)) from exc


@app.post("/api/training-sessions/{session_id}/positions/close")
def close_position(session_id: str, payload: ClosePositionRequest | None = None, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        request = payload or ClosePositionRequest()
        try:
            return place_order(db, session, OrderCreate(
                side="close",
                quantity="1",
                expected_cursor=request.expected_cursor,
                idempotency_key=request.idempotency_key,
            ))
        except ValueError as exc:
            raise HTTPException(409 if "游标" in str(exc) else 400, str(exc)) from exc


@app.put("/api/training-sessions/{session_id}/risk-orders")
def risk_orders(session_id: str, payload: RiskOrderUpdate, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        return update_risk(db, session, payload)


@app.post("/api/training-sessions/{session_id}/notes")
def training_note(session_id: str, payload: NoteCreate, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        return add_note(db, session, payload)


@app.get("/api/training-sessions/{session_id}/notes")
def training_notes(session_id: str, db: Session = Depends(get_db)):
    session = db.get(TrainingSession, session_id)
    if not session:
        raise HTTPException(404, "训练不存在")
    notes = db.scalars(select(TradeNote).where(TradeNote.session_id == session_id).order_by(TradeNote.created_at)).all()
    result = []
    for note in notes:
        try:
            tags = json.loads(note.tags_json or "[]")
        except json.JSONDecodeError:
            tags = []
        result.append({"id": note.id, "plan": note.plan, "tags": tags, "confidence": note.confidence, "mood": note.mood, "followed_plan": None if note.followed_plan is None else bool(note.followed_plan), "exit_reason": note.exit_reason, "created_at": note.created_at.isoformat()})
    return result


@app.put("/api/training-sessions/{session_id}/checkpoint")
def training_checkpoint(session_id: str, payload: TrainingCheckpoint, db: Session = Depends(get_db)):
    with _session_lock(session_id):
        session = db.get(TrainingSession, session_id)
        if not session:
            raise HTTPException(404, "训练不存在")
        checkpoint_json = payload.model_dump_json()
        if len(checkpoint_json.encode("utf-8")) > CHECKPOINT_MAX_BYTES:
            raise HTTPException(413, f"检查点数据过大（上限 {CHECKPOINT_MAX_BYTES // 1024}KB）")
        session.checkpoint_json = checkpoint_json
        session.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
        return {"ok": True, "updated_at": session.updated_at.isoformat()}


@app.get("/api/reports/{session_id}")
def training_report(session_id: str, db: Session = Depends(get_db)):
    session = db.get(TrainingSession, session_id)
    if not session:
        raise HTTPException(404, "训练不存在")
    if session.status != "completed":
        raise HTTPException(400, "训练完成后才能查看复盘报告")
    return report(db, session)


@app.get("/api/reports/{session_id}/snapshot")
def training_trade_snapshot(session_id: str, entry_cursor: int = Query(..., ge=1), exit_cursor: int = Query(..., ge=1), timeframe: str | None = Query(default=None), db: Session = Depends(get_db)):
    session = db.get(TrainingSession, session_id)
    if not session:
        raise HTTPException(404, "训练不存在")
    selected_timeframe = timeframe or session.timeframe
    if selected_timeframe not in TIMEFRAME_MINUTES:
        raise HTTPException(400, "不支持的行情周期")
    return trade_snapshot(db, session, entry_cursor, exit_cursor, selected_timeframe)


def _load_normalized_report(db: Session, session: TrainingSession) -> dict:
    """Load or recompute a session report, normalizing older trade_count/win_rate."""
    parsed = None
    if session.report_json:
        try:
            value = json.loads(session.report_json)
            parsed = value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            parsed = None
    if parsed is None:
        return report(db, session)
    # Older persisted reports counted both the opening and closing order rows.
    # Normalize them at the API boundary so archived sessions immediately use
    # completed round trips as trades.
    wins = int(parsed.get("wins", 0) or 0)
    losses = int(parsed.get("losses", 0) or 0)
    close_rows = [row for row in parsed.get("orders", []) if isinstance(row, dict) and row.get("side") == "close"]
    trade_count = len(close_rows) if close_rows else wins + losses
    return {**parsed, "trade_count": trade_count, "win_rate": wins / trade_count * 100 if trade_count else 0}


@app.get("/api/reports")
def reports_list(limit: int = Query(default=200, ge=1, le=2000), db: Session = Depends(get_db)):
    result = []
    sessions = db.scalars(select(TrainingSession).where(TrainingSession.status == "completed").order_by(TrainingSession.updated_at.desc()).limit(limit)).all()
    fields = ("session_id", "symbol", "timeframe", "training_start", "training_end", "initial_equity", "final_equity", "return_pct", "max_drawdown_pct", "trade_count", "win_rate", "profit_factor", "wins", "losses", "open_position")
    for session in sessions:
        parsed = _load_normalized_report(db, session)
        result.append({**{field: parsed.get(field) for field in fields}, "status": session.status, "mode": session.mode, "updated_at": session.updated_at.isoformat()})
    return result


@app.get("/api/statistics/summary")
def statistics(db: Session = Depends(get_db)):
    sessions = list(db.scalars(select(TrainingSession)).all())
    completed = [x for x in sessions if x.status == "completed"]
    report_rows = [_load_normalized_report(db, session) for session in completed]
    returns = [float(item.get("return_pct", 0)) for item in report_rows]
    wins = sum(int(item.get("wins", 0)) for item in report_rows)
    losses = sum(int(item.get("losses", 0)) for item in report_rows)
    trade_count = sum(int(item.get("trade_count", 0)) for item in report_rows)
    historical_total_profit = sum(float(item.get("final_equity", 0)) - float(item.get("initial_equity", 0)) for item in report_rows)
    return {"training_count": len(sessions), "completed_count": len(completed), "win_rate": round(wins / trade_count * 100, 1) if trade_count else 0, "average_return": round(sum(returns) / len(returns), 2) if returns else 0, "historical_total_profit": round(historical_total_profit, 2)}


@app.get("/api/settings")
def get_settings(db: Session = Depends(get_db)):
    values = {x.key: x.value for x in db.query(AppSetting).all()}
    values["proxy_port"] = int(values.get("proxy_port", "7897"))
    return values


@app.put("/api/settings")
def update_settings(payload: SettingsUpdate, db: Session = Depends(get_db)):
    for key, value in payload.model_dump().items():
        row = db.get(AppSetting, key)
        if row is None:
            row = AppSetting(key=key, value=str(value))
            db.add(row)
        else:
            row.value = str(value)
    db.commit()
    values = {x.key: x.value for x in db.query(AppSetting).all()}
    values["proxy_port"] = int(values.get("proxy_port", "7897"))
    return values
