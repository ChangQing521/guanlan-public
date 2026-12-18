"""Pure-ish trading calculations kept separate from replay orchestration."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from ..models import Instrument, Position, TrainingSession


ZERO = Decimal("0")


def money(value: Decimal) -> str:
    # Keep sub-cent fees and PnL in the ledger. The UI can format them for
    # display, but rounding every event to cents makes small valid positions
    # silently free to trade.
    return str(value.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP))


def dec(value: str | int | float | Decimal | None) -> Decimal:
    if value is None or value is False:
        return ZERO
    if isinstance(value, str) and not value.strip():
        return ZERO
    result = Decimal(str(value)) if not isinstance(value, Decimal) else value
    if not result.is_finite():
        raise ValueError("数值必须是有限数")
    return result


def execution_price(item: Instrument, price: Decimal, side: str, adverse: bool = True) -> Decimal:
    spread = dec(item.spread_value)
    if item.spread_mode == "percentage":
        spread = price * spread
    slippage = dec(item.slippage_value)
    if item.slippage_mode == "percentage":
        slippage = price * slippage
    adjustment = spread / 2 + slippage
    if side == "long":
        return price + adjustment if adverse else price - adjustment
    return price - adjustment if adverse else price + adjustment


def risk_per_unit(item: Instrument, entry_price: Decimal, stop_price: Decimal, side: str) -> Decimal:
    exit_side = "short" if side == "long" else "long"
    stop_fill = execution_price(item, stop_price, exit_side)
    contract_size = dec(item.contract_size)
    entry_fee = abs(entry_price * contract_size * dec(item.taker_fee_rate))
    exit_fee = abs(stop_fill * contract_size * dec(item.taker_fee_rate))
    return abs(entry_price - stop_fill) * contract_size + entry_fee + exit_fee


def equity(session: TrainingSession, position: Position, price: Decimal, item: Instrument) -> Decimal:
    quantity = dec(position.quantity)
    contract_size = dec(item.contract_size)
    unrealized = ZERO
    if position.side == "long":
        unrealized = (price - dec(position.avg_price)) * quantity * contract_size
    elif position.side == "short":
        unrealized = (dec(position.avg_price) - price) * quantity * contract_size
    position.unrealized_pnl = money(unrealized)
    return dec(session.cash) + unrealized


def liquidation_required(session: TrainingSession, position: Position, item: Instrument, price: Decimal) -> bool:
    if not position.side or dec(position.quantity) <= ZERO:
        return False
    current_equity = equity(session, position, price, item)
    maintenance = abs(price * dec(position.quantity) * dec(item.contract_size)) * dec(item.maintenance_margin_rate)
    return current_equity <= maintenance
