from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def backup_dir(data_dir: Path) -> Path:
    path = data_dir / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _market_manifest(data_dir: Path) -> dict:
    market_dir = data_dir / "market"
    files = []
    total_bytes = 0
    if market_dir.exists():
        for path in sorted(item for item in market_dir.rglob("*") if item.is_file()):
            stat = path.stat()
            size = int(stat.st_size)
            total_bytes += size
            files.append({"path": path.relative_to(data_dir).as_posix(), "bytes": size, "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()})
    return {"root": "market", "file_count": len(files), "total_bytes": total_bytes, "files": files}


def _snapshot_database(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    source_db = sqlite3.connect(source)
    target_db = sqlite3.connect(target)
    try:
        source_db.backup(target_db)
        target_db.commit()
    finally:
        target_db.close()
        source_db.close()


def create_backup(data_dir: Path) -> dict:
    database = data_dir / "app.db"
    if not database.exists():
        raise FileNotFoundError("SQLite 数据库不存在")
    created = utcnow()
    filename = f"kline-backup-{created.strftime('%Y%m%d-%H%M%S-%f')}.zip"
    destination = backup_dir(data_dir) / filename
    market = _market_manifest(data_dir)
    manifest = {"format": 1, "created_at": created.isoformat(), "database": "app.db", "market": market}
    with tempfile.TemporaryDirectory(prefix="kline-backup-") as temp_dir:
        snapshot = Path(temp_dir) / "app.db"
        _snapshot_database(database, snapshot)
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.write(snapshot, "app.db")
            archive.writestr("market-manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    prune_backups(data_dir)
    return {"filename": filename, "created_at": created.isoformat(), "database_bytes": database.stat().st_size, "market_file_count": market["file_count"], "market_bytes": market["total_bytes"]}


MAX_BACKUPS = 20


def list_backups(data_dir: Path) -> list[dict]:
    result = []
    for path in sorted(backup_dir(data_dir).glob("kline-backup-*.zip"), key=lambda item: item.stat().st_mtime, reverse=True):
        result.append({"filename": path.name, "bytes": path.stat().st_size, "modified_at": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()})
    return result


def prune_backups(data_dir: Path, keep: int = MAX_BACKUPS) -> list[str]:
    """Delete oldest backups beyond ``keep``. Returns removed filenames."""
    paths = sorted(backup_dir(data_dir).glob("kline-backup-*.zip"), key=lambda item: item.stat().st_mtime, reverse=True)
    removed = []
    for path in paths[keep:]:
        try:
            path.unlink()
            removed.append(path.name)
        except OSError:
            continue
    return removed


def get_backup_path(data_dir: Path, filename: str) -> Path:
    candidate = (backup_dir(data_dir) / filename).resolve()
    if candidate.parent != backup_dir(data_dir).resolve() or candidate.suffix.lower() != ".zip" or not candidate.exists():
        raise FileNotFoundError("备份文件不存在")
    return candidate


def restore_backup(data_dir: Path, filename: str) -> dict:
    archive_path = get_backup_path(data_dir, filename)
    database = data_dir / "app.db"
    max_member_bytes = 2 * 1024 * 1024 * 1024  # 2 GiB uncompressed cap
    with tempfile.TemporaryDirectory(prefix="kline-restore-") as temp_dir:
        extracted = Path(temp_dir) / "app.db"
        with zipfile.ZipFile(archive_path) as archive:
            if "app.db" not in archive.namelist():
                raise ValueError("备份中没有 app.db")
            info = archive.getinfo("app.db")
            if info.file_size > max_member_bytes:
                raise ValueError(f"备份中的 app.db 过大（{info.file_size} 字节），已拒绝恢复")
            archive.extract("app.db", temp_dir)
        connection = sqlite3.connect(extracted)
        try:
            check = connection.execute("PRAGMA quick_check").fetchone()
            if not check or check[0] != "ok":
                raise ValueError("备份数据库未通过 SQLite 完整性检查")
            # Require core tables so a foreign SQLite file cannot replace the app DB.
            required = {"instruments", "candles", "training_sessions"}
            found = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            missing = required - found
            if missing:
                raise ValueError(f"备份数据库缺少必要表：{', '.join(sorted(missing))}")
        finally:
            connection.close()
        safety = None
        if database.exists():
            safety = data_dir / f"app.db.pre-restore-{utcnow().strftime('%Y%m%d-%H%M%S-%f')}"
            # Keep the current database in place until the validated restore is
            # ready for one atomic replace. If replace fails, the live DB is
            # untouched and this consistent snapshot remains recoverable.
            _snapshot_database(database, safety)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{database}{suffix}")
            if sidecar.exists():
                sidecar.unlink()
        os.replace(extracted, database)
    return {"filename": filename, "restored": True, "database": database.name, "safety_database": safety.name if safety else None}


def system_health(data_dir: Path, database_ok: bool = True) -> dict:
    database = data_dir / "app.db"
    market = _market_manifest(data_dir)
    usage = shutil.disk_usage(data_dir)
    latest = list_backups(data_dir)[:1]
    return {"status": "ok" if database_ok and database.exists() else "warning", "database": {"path": database.name, "exists": database.exists(), "bytes": database.stat().st_size if database.exists() else 0, "ok": database_ok}, "market": market, "disk": {"free_bytes": usage.free, "total_bytes": usage.total}, "latest_backup": latest[0] if latest else None}
