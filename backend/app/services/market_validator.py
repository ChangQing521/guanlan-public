from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Callable, Iterable

from ..models import Candle
from .trading_math import dec


@dataclass(frozen=True)
class MarketIssue:
    code: str
    message: str
    timestamp: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {"code": self.code, "message": self.message, "timestamp": self.timestamp}


def gold_market_closed(stamp: datetime) -> bool:
    """Return True when XAUUSD/CFD gold is scheduled closed at ``stamp`` (UTC).

    Session shape (UTC), approximating US Eastern with DST:
    - Summer (approx Mar–Nov): daily break 21:00–21:59 UTC (17:00 ET).
    - Winter (approx Nov–Mar): daily break 22:00–22:59 UTC (17:00 ET).
    - Friday from the daily break through the weekend.
    - Sunday reopens around 21:00–22:00 depending on DST.

    DST limitation: the exact transition week is not distinguished by a
    timezone database. We pick the winter/summer hour from the month so the
    common case matches CFD session calendars.
    """
    weekday = stamp.weekday()  # Mon=0 .. Sun=6
    hour = stamp.hour
    # Rough US DST window: second Sunday in March .. first Sunday in November.
    # Month-based approximation is enough for gap classification.
    month = stamp.month
    summer = 3 <= month <= 10
    daily_break_hour = 21 if summer else 22
    if weekday == 5:  # Saturday fully closed
        return True
    if weekday == 6:  # Sunday: open from 21:00 UTC (permissive across DST)
        return hour < 21
    if weekday == 4 and hour >= daily_break_hour:  # Friday close into the weekend
        return True
    # Mon–Thu daily break only.
    return hour == daily_break_hour


def _span_only_scheduled_closed(previous: datetime, current: datetime, step: timedelta, market_closed: Callable[[datetime], bool]) -> bool:
    """True when every missing stamp between previous and current is closed."""
    cursor = previous + step
    while cursor < current:
        if not market_closed(cursor):
            return False
        cursor += step
    return True


def validate_candles(
    rows: Iterable[Candle],
    timeframe: str = "1m",
    *,
    check_gaps: bool = True,
    market_closed: Callable[[datetime], bool] | None = None,
) -> list[MarketIssue]:
    """Validate a canonical candle batch before it becomes training data.

    ``market_closed`` skips gap issues for scheduled closures. When it is
    omitted, XAUUSD rows automatically use :func:`gold_market_closed` so
    weekend/session breaks are not reported as data gaps.
    """
    ordered = sorted(rows, key=lambda row: row.timestamp_utc)
    issues: list[MarketIssue] = []
    step = timedelta(minutes={"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}.get(timeframe, 1))
    previous = None
    seen: set[object] = set()
    for row in ordered:
        stamp = row.timestamp_utc
        stamp_text = stamp.isoformat() if stamp else None
        if stamp in seen:
            issues.append(MarketIssue("duplicate_timestamp", "存在重复的行情时间戳", stamp_text))
        seen.add(stamp)
        try:
            open_price, high, low, close, volume = (dec(value) for value in (row.open, row.high, row.low, row.close, row.volume))
            if min(open_price, high, low, close) <= Decimal("0") or volume < Decimal("0"):
                issues.append(MarketIssue("invalid_value", "OHLC 必须大于 0，成交量不能为负数", stamp_text))
            elif high < max(open_price, close) or low > min(open_price, close):
                issues.append(MarketIssue("invalid_ohlc", "最高价/最低价与开收盘价不一致", stamp_text))
        except (InvalidOperation, TypeError, ValueError):
            issues.append(MarketIssue("invalid_number", "行情价格或成交量不是有效数字", stamp_text))
        if previous is not None and check_gaps:
            delta = stamp - previous
            if delta > step:
                closed_check = market_closed
                if closed_check is None and getattr(row, "symbol", None) == "XAUUSD":
                    closed_check = gold_market_closed
                if closed_check is not None and _span_only_scheduled_closed(previous, stamp, step, closed_check):
                    pass  # scheduled market closure, not a data gap
                else:
                    issues.append(MarketIssue("gap", f"行情存在缺口：预期间隔 {step}，实际间隔 {delta}", stamp_text))
            elif delta < step:
                issues.append(MarketIssue("out_of_order", "行情时间戳不按周期递增", stamp_text))
        previous = stamp
    return issues
