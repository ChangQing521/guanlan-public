"""Persist detailed market sync progress and proxy metadata."""

from __future__ import annotations

from alembic import op
from sqlalchemy import Column, Integer, String, inspect

from app import models  # noqa: F401 - register current metadata


revision = "0002_market_job_progress"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("market_jobs")}
    table = models.MarketJob.__table__.c
    additions = (
        ("sync_start_utc", table.sync_start_utc.copy()),
        ("sync_end_utc", table.sync_end_utc.copy()),
        ("cursor_utc", table.cursor_utc.copy()),
        ("processed_count", Column("processed_count", Integer, nullable=False, server_default="0")),
        ("total_estimate", Column("total_estimate", Integer, nullable=False, server_default="0")),
        ("chunks_completed", Column("chunks_completed", Integer, nullable=False, server_default="0")),
        ("chunks_total", Column("chunks_total", Integer, nullable=False, server_default="0")),
        ("proxy_url", Column("proxy_url", String(255), nullable=True)),
    )
    for name, column in additions:
        if name not in columns:
            op.add_column("market_jobs", column)


def downgrade() -> None:
    raise RuntimeError("行情同步进度字段不支持自动降级，请先恢复备份数据库")
