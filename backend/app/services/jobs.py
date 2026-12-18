from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..models import MarketJob
from .market_data import sync_binance_futures


_sync_job_create_lock = threading.Lock()


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def job_payload(job: MarketJob) -> dict:
    result = None
    if job.result_json:
        try:
            result = json.loads(job.result_json)
        except json.JSONDecodeError:
            result = {"message": job.result_json}
    return {
        "job_id": job.id,
        "kind": job.kind,
        "symbol": job.symbol,
        "timeframe": job.timeframe,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "sync_start": job.sync_start_utc.isoformat() if job.sync_start_utc else None,
        "sync_end": job.sync_end_utc.isoformat() if job.sync_end_utc else None,
        "cursor": job.cursor_utc.isoformat() if job.cursor_utc else None,
        "processed_count": job.processed_count,
        "total_estimate": job.total_estimate,
        "chunks_completed": job.chunks_completed,
        "chunks_total": job.chunks_total,
        "proxy_url": job.proxy_url,
        "result": result,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


def find_active_sync(db: Session, symbol: str) -> MarketJob | None:
    return db.scalar(
        select(MarketJob)
        .where(MarketJob.kind == "crypto-sync", MarketJob.symbol == symbol, MarketJob.status.in_(["queued", "running", "cancelling"]))
        .order_by(MarketJob.created_at.desc())
        .limit(1)
    )


def create_sync_job(db: Session, symbol: str, timeframe: str, start_time: datetime, end_time: datetime, proxy_url: str | None, total_estimate: int, chunks_total: int) -> tuple[MarketJob, bool]:
    """Return ``(job, created)`` so callers never launch an existing job twice."""
    with _sync_job_create_lock:
        # End any read snapshot started by the caller before entering the
        # process lock, otherwise it may not see the winner's commit.
        db.rollback()
        existing = db.scalar(
            select(MarketJob).where(
                MarketJob.kind == "crypto-sync",
                MarketJob.symbol == symbol,
                MarketJob.status.in_(["queued", "running", "cancelling"]),
            ).limit(1)
        )
        if existing:
            return existing, False
        job = MarketJob(id=f"sync-{symbol.lower()}-{timeframe}-{uuid4().hex[:10]}", kind="crypto-sync", symbol=symbol, timeframe=timeframe, status="queued", progress=0, created_at=utcnow())
        job.sync_start_utc = start_time.replace(tzinfo=None)
        job.sync_end_utc = end_time.replace(tzinfo=None)
        job.cursor_utc = start_time.replace(tzinfo=None)
        job.total_estimate = total_estimate
        job.chunks_total = chunks_total
        job.proxy_url = proxy_url
        db.add(job)
        db.commit()
        db.refresh(job)
        return job, True


def reclaim_stale_jobs(db: Session, older_than_minutes: int = 120) -> int:
    """Mark jobs stuck in running/queued after a process crash as failed."""
    from datetime import timedelta
    cutoff = utcnow() - timedelta(minutes=older_than_minutes)
    stale = db.scalars(
        select(MarketJob).where(
            MarketJob.status.in_(["queued", "running", "cancelling"]),
            MarketJob.created_at < cutoff,
        )
    ).all()
    for job in stale:
        job.status = "failed"
        job.message = "进程中断导致任务未完成，可重新发起同步（已写入数据会保留）。"
        job.finished_at = utcnow()
    if stale:
        db.commit()
    return len(stale)


def run_crypto_sync_job(job_id: str, symbol: str, timeframe: str, start_time: datetime, end_time: datetime) -> None:
    db = SessionLocal()
    try:
        job = db.get(MarketJob, job_id)
        if not job:
            return
        if job.status in {"cancelling", "cancelled"}:
            job.status = "cancelled"
            job.finished_at = utcnow()
            db.commit()
            return
        job.status = "running"
        job.progress = 5
        job.started_at = utcnow()
        job.message = f"正在通过系统代理从 Binance Futures 获取 {timeframe} 行情…"
        db.commit()
        def is_cancelled() -> bool:
            status = db.scalar(select(MarketJob.status).where(MarketJob.id == job_id))
            return status in {"cancelling", "cancelled"}

        def update_progress(details: dict) -> None:
            live_status = db.scalar(select(MarketJob.status).where(MarketJob.id == job_id))
            if live_status in {"cancelling", "cancelled"}:
                return
            live_job = db.get(MarketJob, job_id)
            if not live_job:
                return
            live_job.progress = int(details.get("progress", live_job.progress))
            live_job.message = str(details.get("message", live_job.message or "正在同步行情…"))
            live_job.cursor_utc = details.get("cursor_utc") or live_job.cursor_utc
            live_job.processed_count = int(details.get("processed_count", live_job.processed_count))
            live_job.chunks_completed = int(details.get("chunks_completed", live_job.chunks_completed))
            db.commit()

        result = sync_binance_futures(db, symbol, start_time, end_time, timeframe=timeframe, cancel_check=is_cancelled, progress_callback=update_progress, proxy_url=job.proxy_url)
        job = db.get(MarketJob, job_id)
        if not job:
            return
        db.refresh(job)
        # A stop request can arrive while the final derived-frame rebuild is
        # running.  Preserve that user intent instead of reporting a completed
        # job after the request was accepted.
        stop_requested = job.status in {"cancelling", "cancelled"}
        job.progress = 100
        job.result_json = json.dumps(result, ensure_ascii=False)
        job.finished_at = utcnow()
        if stop_requested or result.get("status") == "cancelled":
            job.status = "cancelled"
            job.message = "已停止同步，已写入的数据会保留，下次可继续断点同步。"
        elif result.get("status") == "error":
            job.status = "failed"
            job.message = result.get("message", "行情同步失败")
        else:
            job.status = "completed"
            job.message = f"已完成，共处理 {result.get('inserted', 0)} 根 {timeframe} K 线。"
        db.commit()
    except Exception as exc:
        db.rollback()
        job = db.get(MarketJob, job_id)
        if job:
            job.status = "failed"
            job.progress = 100
            job.message = f"行情同步失败：{exc}"
            job.finished_at = utcnow()
            db.commit()
    finally:
        db.close()
