"""Baseline the existing single-user database and add current hardening fields."""

from __future__ import annotations

from alembic import op
from sqlalchemy import inspect

from app import models  # noqa: F401 - register all model metadata
from app.db import Base


revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {column["name"] for column in inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    # create_all is used only by this baseline migration for a brand-new local
    # database. Future schema changes belong in numbered revisions below it.
    Base.metadata.create_all(bind=bind)
    columns = _columns("training_sessions")
    if "checkpoint_json" not in columns:
        op.add_column("training_sessions", models.TrainingSession.__table__.c.checkpoint_json.copy())
    order_columns = _columns("orders")
    if "idempotency_key" not in order_columns:
        op.add_column("orders", models.Order.__table__.c.idempotency_key.copy())
    indexes = {index["name"] for index in inspect(bind).get_indexes("orders")}
    if "uq_orders_session_idempotency" not in indexes:
        op.create_index("uq_orders_session_idempotency", "orders", ["session_id", "idempotency_key"], unique=True)


def downgrade() -> None:
    # A personal database should not silently lose data on downgrade. Keep the
    # baseline reversible only through an explicit database restore.
    raise RuntimeError("基线迁移不支持自动降级，请先恢复备份数据库")
