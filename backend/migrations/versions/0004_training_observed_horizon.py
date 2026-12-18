"""Persist the absolute market horizon across timeframe switches."""

from __future__ import annotations

from alembic import op
from sqlalchemy import inspect

from app import models  # noqa: F401


revision = "0004_training_observed_horizon"
down_revision = "0003_market_job_timeframe"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("training_sessions")}
    if "observed_until_utc" not in columns:
        op.add_column("training_sessions", models.TrainingSession.__table__.c.observed_until_utc.copy())


def downgrade() -> None:
    raise RuntimeError("训练观察边界字段不支持自动降级，请先恢复备份数据库")
