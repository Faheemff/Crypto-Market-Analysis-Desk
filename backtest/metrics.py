"""Backtest return, trade-quality, drawdown, Sharpe, and loss-streak statistics."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import sqrt

from core.models import Trade
from core.utils import utc_day_key


@dataclass(frozen=True)
class Metrics:
    """Text-friendly set of backtest metrics with explicit units and assumptions."""

    total_return_pct: float
    win_rate_pct: float
    average_win: float
    average_loss: float
    profit_factor: float | None
    expectancy: float
    max_drawdown_pct: float
    sharpe_ratio: float | None
    sharpe_assumption: str
    trades_per_day: float
    longest_losing_streak: int
    trade_count: int


def calculate_metrics(trades: list[Trade], equity_curve: list[tuple[int, Decimal]], starting_balance: Decimal) -> Metrics:
    """Compute net-of-fees metrics; Sharpe uses UTC daily returns and sqrt(365)."""
    if starting_balance <= 0:
        raise ValueError("starting_balance must be positive")
    end_equity = equity_curve[-1][1] if equity_curve else starting_balance
    total_return = float((end_equity / starting_balance - 1) * 100)
    wins = [float(trade.pnl) for trade in trades if trade.pnl > 0]
    losses = [float(trade.pnl) for trade in trades if trade.pnl < 0]
    total_wins, total_losses = sum(wins), abs(sum(losses))
    profit_factor = total_wins / total_losses if total_losses > 0 else (float("inf") if total_wins > 0 else None)
    average_win = sum(wins) / len(wins) if wins else 0.0
    average_loss = sum(losses) / len(losses) if losses else 0.0
    expectancy = sum(float(trade.pnl) for trade in trades) / len(trades) if trades else 0.0
    win_rate = len(wins) / len(trades) * 100 if trades else 0.0

    peak = starting_balance
    max_drawdown = 0.0
    for _, equity in equity_curve:
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, float((peak - equity) / peak * 100))

    daily_equity: dict[str, Decimal] = {}
    for timestamp, equity in equity_curve:
        daily_equity[utc_day_key(timestamp)] = equity
    daily_values = [float(value) for _, value in sorted(daily_equity.items())]
    daily_returns = [(current / previous) - 1 for previous, current in zip(daily_values, daily_values[1:]) if previous > 0]
    if len(daily_returns) >= 2:
        mean_return = sum(daily_returns) / len(daily_returns)
        variance = sum((value - mean_return) ** 2 for value in daily_returns) / len(daily_returns)
        standard_deviation = sqrt(variance)
        sharpe = mean_return / standard_deviation * sqrt(365) if standard_deviation > 0 else None
    else:
        sharpe = None

    if equity_curve:
        span_days = max(1.0, (equity_curve[-1][0] - equity_curve[0][0]) / 86_400_000)
    elif trades:
        span_days = max(1.0, (max(trade.closed_at for trade in trades) - min(trade.opened_at for trade in trades)) / 86_400_000)
    else:
        span_days = 1.0
    streak = longest_streak = 0
    for trade in trades:
        if trade.pnl < 0:
            streak += 1
            longest_streak = max(longest_streak, streak)
        else:
            streak = 0
    return Metrics(
        total_return_pct=total_return,
        win_rate_pct=win_rate,
        average_win=average_win,
        average_loss=average_loss,
        profit_factor=profit_factor,
        expectancy=expectancy,
        max_drawdown_pct=max_drawdown,
        sharpe_ratio=sharpe,
        sharpe_assumption="UTC daily returns, zero risk-free rate, population standard deviation, annualized by sqrt(365); undefined with fewer than two daily returns or zero variance.",
        trades_per_day=len(trades) / span_days,
        longest_losing_streak=longest_streak,
        trade_count=len(trades),
    )
