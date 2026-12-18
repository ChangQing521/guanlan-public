from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.services.jobs import create_sync_job


def test_create_sync_job_returns_existing_without_relaunch(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'jobs.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    first_db = factory()
    second_db = factory()
    start = datetime(2026, 1, 1)
    end = start + timedelta(days=1)
    try:
        first, first_created = create_sync_job(first_db, "BTCUSDT", "1m", start, end, None, 1440, 1)
        second, second_created = create_sync_job(second_db, "BTCUSDT", "1m", start, end, None, 1440, 1)
        assert first_created is True
        assert second_created is False
        assert second.id == first.id
    finally:
        first_db.close()
        second_db.close()
        engine.dispose()
