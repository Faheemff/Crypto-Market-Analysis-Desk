"""Portfolio marks, unrealized PnL, equity, and margin usage."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from core.models import Position, Side


@dataclass(frozen=True)
class PortfolioSnapshot:
    """A consistent read-only mark of cash, equity, risk exposure, and open count."""

    balance: Decimal
    equity: Decimal
    unrealized_pnl: Decimal
    margin_used: Decimal
    open_positions: int


def directional_pnl(side: Side, entry: Decimal, exit_price: Decimal, quantity: Decimal) -> Decimal:
    """Return gross base-coin PnL: long (exit-entry)*qty; short (entry-exit)*qty."""
    return (exit_price - entry) * quantity if side == Side.LONG else (entry - exit_price) * quantity


class Portfolio:
    """Calculate quote equity from executor cash and current position marks."""

    def __init__(self, taker_fee_bps: Decimal, slippage_bps: Decimal, leverage: int) -> None:
        if taker_fee_bps < 0 or slippage_bps < 0 or leverage < 1:
            raise ValueError("invalid portfolio cost or leverage configuration")
        self.taker_fee_bps = taker_fee_bps
        self.slippage_bps = slippage_bps
        self.leverage = leverage

    def snapshot(self, balance: Decimal, positions: list[Position], marks: dict[str, Decimal]) -> PortfolioSnapshot:
        """Mark every position and reserve initial margin without mutating the account."""
        unrealized = Decimal("0")
        margin = Decimal("0")
        open_count = 0
        exit_cost_rate = (self.taker_fee_bps + self.slippage_bps) / Decimal("10000")
        for position in positions:
            if position.closed_at is not None:
                continue
            mark = marks.get(position.symbol)
            if mark is None or mark <= 0:
                continue
            gross = directional_pnl(position.side, position.entry, mark, position.quantity)
            exit_cost = position.quantity * mark * exit_cost_rate
            unrealized += gross - exit_cost
            margin += position.quantity * position.entry / Decimal(self.leverage)
            open_count += 1
        return PortfolioSnapshot(balance, balance + unrealized, unrealized, margin, open_count)
