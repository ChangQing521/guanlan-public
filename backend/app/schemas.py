from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class TrainingCreate(BaseModel):
    symbol: str = "BTCUSDT"
    random_symbol: bool = False
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1h"
    mode: Literal["free", "blind"] = "free"
    start_time: datetime | None = None
    initial_equity: str = Field(default="1000", pattern=r"^\d+(\.\d{1,2})?$")
    leverage: int = Field(default=10, ge=1, le=50)
    hide_symbol: bool = False
    hide_date: bool = False

    @field_validator("initial_equity")
    @classmethod
    def initial_equity_must_be_positive(cls, value: str) -> str:
        if Decimal(value) <= 0:
            raise ValueError("初始保证金必须大于 0")
        return value


class TimeframeSwitch(BaseModel):
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"]


class AdvanceRequest(BaseModel):
    """Optimistic-concurrency guard for candle advance."""

    expected_cursor: int | None = Field(default=None, ge=0)
    idempotency_key: str | None = None


class ClosePositionRequest(BaseModel):
    expected_cursor: int | None = Field(default=None, ge=0)
    idempotency_key: str | None = Field(default=None, max_length=128)


class TrainingCheckpoint(BaseModel):
    """UI-only state that is safe to restore when a personal session is reopened."""

    note: str = ""
    indicators: list[dict[str, Any]] = Field(default_factory=list)
    drawings: list[dict[str, Any]] = Field(default_factory=list)
    tool: str = "crosshair"


class BackupRestore(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    confirm: bool = False


class OrderCreate(BaseModel):
    side: Literal["long", "short", "close"]
    quantity: str = Field(pattern=r"^\d+(\.\d+)?$")
    leverage: int | None = Field(default=None, ge=1, le=50)
    stop_loss: str | None = Field(default=None, pattern=r"^\d+(\.\d+)?$")
    take_profit: str | None = Field(default=None, pattern=r"^\d+(\.\d+)?$")
    risk_percent: str | None = Field(default=None, pattern=r"^\d+(\.\d+)?$")
    plan: str | None = Field(default=None, max_length=2000)
    idempotency_key: str | None = None
    # H-look: optional optimistic-concurrency guard.  When provided the
    # engine rejects the order if the session has moved past this cursor /
    # bar time (409-style conflict).
    expected_cursor: int | None = Field(default=None, ge=0)
    client_bar_time: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def risk_is_required_for_open(self):
        if self.side != "close" and (not self.stop_loss or not self.take_profit):
            raise ValueError("开仓必须同时设置止损价和止盈价")
        if self.side != "close" and not (self.plan or "").strip():
            raise ValueError("开仓前必须填写交易计划")
        if self.risk_percent is not None and (Decimal(self.risk_percent) <= 0 or Decimal(self.risk_percent) > 100):
            raise ValueError("单笔风险比例必须在 0 到 100% 之间")
        return self


class RiskOrderUpdate(BaseModel):
    stop_loss: str | None = None
    take_profit: str | None = None


class NoteCreate(BaseModel):
    plan: str = Field(default="", max_length=2000)
    tags: list[str] = []
    confidence: int = Field(default=3, ge=1, le=5)
    mood: str = "平静"
    followed_plan: bool | None = None
    exit_reason: str | None = None


class CryptoSyncRequest(BaseModel):
    symbol: str = Field(default="BTCUSDT", min_length=3, max_length=32, pattern=r"^[A-Za-z0-9]+$")
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1m"
    start_time: datetime | None = None
    end_time: datetime | None = None
    days: int = Field(default=365, ge=1, le=730)


class GapRepairRequest(BaseModel):
    symbol: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9]+$")
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1m"
    start_time: datetime
    end_time: datetime


class SettingsUpdate(BaseModel):
    timezone: str = "Asia/Shanghai"
    theme: Literal["dark", "light"] = "dark"
    default_equity: str = "1000"
    proxy_port: int = Field(default=7897, ge=1, le=65535)
