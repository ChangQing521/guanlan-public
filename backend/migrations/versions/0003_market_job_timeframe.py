"""Store the timeframe selected for each Binance market sync job."""

from __future__ import annotations

from alembic import op
from sqlalchemy import Column, String, inspect

from app import models  # noqa: F401


revision = "0003_market_job_timeframe"
down_revision = "0002_market_job_progress"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("market_jobs")}
    if "timeframe" not in columns:
        op.add_column("market_jobs", Column("timeframe", String(8), nullable=False, server_default="1m"))


def downgrade() -> None:
    raise RuntimeError("行情同步周期字段不支持自动降级，请先恢复备份数据库")
