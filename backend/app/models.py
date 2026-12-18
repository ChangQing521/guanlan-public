from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class Instrument(Base):
    __tablename__ = "instruments"
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    market_type: Mapped[str] = mapped_column(String(32))
    display_name: Mapped[str] = mapped_column(String(64))
    price_precision: Mapped[int] = mapped_column(Integer, default=2)
    quantity_precision: Mapped[int] = mapped_column(Integer, default=4)
    min_quantity: Mapped[str] = mapped_column(String(32), default="0.001")
    contract_size: Mapped[str] = mapped_column(String(32), default="1")
    leverage_min: Mapped[int] = mapped_column(Integer, default=1)
    leverage_max: Mapped[int] = mapped_column(Integer, default=50)
    taker_fee_rate: Mapped[str] = mapped_column(String(32), default="0.0004")
    spread_mode: Mapped[str] = mapped_column(String(16), default="percentage")
    spread_value: Mapped[str] = mapped_column(String(32), default="0.0002")
    slippage_mode: Mapped[str] = mapped_column(String(16), default="percentage")
    slippage_value: Mapped[str] = mapped_column(String(32), default="0.0001")
    maintenance_margin_rate: Mapped[str] = mapped_column(String(32), default="0.005")


class Candle(Base):
    __tablename__ = "candles"
    __table_args__ = (UniqueConstraint("symbol", "timeframe", "timestamp_utc"), Index("ix_candles_training_lookup", "symbol", "timeframe", "source", "timestamp_utc"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    market_type: Mapped[str] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(64))
    timestamp_utc: Mapped[datetime] = mapped_column(DateTime, index=True)
    timeframe: Mapped[str] = mapped_column(String(8), index=True)
    open: Mapped[str] = mapped_column(String(64))
    high: Mapped[str] = mapped_column(String(64))
    low: Mapped[str] = mapped_column(String(64))
    close: Mapped[str] = mapped_column(String(64))
    volume: Mapped[str] = mapped_column(String(64), default="0")


class DataRange(Base):
    __tablename__ = "data_ranges"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    start_utc: Mapped[datetime] = mapped_column(DateTime)
    end_utc: Mapped[datetime] = mapped_column(DateTime)
    candle_count: Mapped[int] = mapped_column(Integer, default=0)
    quality: Mapped[str] = mapped_column(String(24), default="ok")


class TrainingSession(Base):
    __tablename__ = "training_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32))
    timeframe: Mapped[str] = mapped_column(String(8))
    mode: Mapped[str] = mapped_column(String(16), default="free")
    data_source: Mapped[str] = mapped_column(String(32), default="mixed")
    status: Mapped[str] = mapped_column(String(16), default="created")
    started_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    cursor: Mapped[int] = mapped_column(Integer, default=200)
    initial_equity: Mapped[str] = mapped_column(String(64), default="1000")
    cash: Mapped[str] = mapped_column(String(64), default="1000")
    realized_pnl: Mapped[str] = mapped_column(String(64), default="0")
    max_steps: Mapped[int] = mapped_column(Integer, default=1000)
    hidden_symbol: Mapped[int] = mapped_column(Integer, default=0)
    hidden_date: Mapped[int] = mapped_column(Integer, default=0)
    seed: Mapped[int] = mapped_column(Integer, default=0)
    training_start_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    training_cursor_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    market_start_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    market_cursor_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    observed_until_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    checkpoint_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (UniqueConstraint("session_id", "idempotency_key", name="uq_orders_session_idempotency"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    side: Mapped[str] = mapped_column(String(8))
    quantity: Mapped[str] = mapped_column(String(64))
    order_type: Mapped[str] = mapped_column(String(16), default="market")
    status: Mapped[str] = mapped_column(String(16), default="filled")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    market_time_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fill_price: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fee: Mapped[str] = mapped_column(String(64), default="0")
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class MarketJob(Base):
    __tablename__ = "market_jobs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    symbol: Mapped[str] = mapped_column(String(32))
    timeframe: Mapped[str] = mapped_column(String(8), default="1m")
    status: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sync_start_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sync_end_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cursor_utc: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    processed_count: Mapped[int] = mapped_column(Integer, default=0)
    total_estimate: Mapped[int] = mapped_column(Integer, default=0)
    chunks_completed: Mapped[int] = mapped_column(Integer, default=0)
    chunks_total: Mapped[int] = mapped_column(Integer, default=0)
    proxy_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Position(Base):
    __tablename__ = "positions"
    session_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    side: Mapped[str | None] = mapped_column(String(8), nullable=True)
    quantity: Mapped[str] = mapped_column(String(64), default="0")
    avg_price: Mapped[str] = mapped_column(String(64), default="0")
    leverage: Mapped[int] = mapped_column(Integer, default=10)
    stop_loss: Mapped[str | None] = mapped_column(String(64), nullable=True)
    take_profit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unrealized_pnl: Mapped[str] = mapped_column(String(64), default="0")


class AccountSnapshot(Base):
    __tablename__ = "account_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    cursor: Mapped[int] = mapped_column(Integer)
    equity: Mapped[str] = mapped_column(String(64))
    cash: Mapped[str] = mapped_column(String(64))
    drawdown: Mapped[str] = mapped_column(String(64), default="0")
    timestamp_utc: Mapped[datetime] = mapped_column(DateTime)


class TradeNote(Base):
    __tablename__ = "trade_notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    plan: Mapped[str] = mapped_column(Text, default="")
    tags_json: Mapped[str] = mapped_column(Text, default="[]")
    confidence: Mapped[int] = mapped_column(Integer, default=3)
    mood: Mapped[str] = mapped_column(String(32), default="平静")
    followed_plan: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
