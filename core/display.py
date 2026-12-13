"""Two-hertz Rich terminal status display kept separate from strategy work."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from rich import box
from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from core.models import NoTrade, Position, Signal


@dataclass(frozen=True)
class DisplayState:
    """One immutable snapshot passed from the async strategy to the dashboard."""

    symbol: str
    mode: str
    price: Decimal | None = None
    spread_bps: Decimal | None = None
    obi: Decimal | None = None
    cvd_slope: Decimal | None = None
    signal: Signal | NoTrade | None = None
    positions: tuple[tuple[Position, Decimal | None], ...] = ()
    today_pnl: Decimal = Decimal("0")
    daily_loss_used_pct: Decimal = Decimal("0")
    loss_streak: int = 0
    cooldown_until_ms: int = 0
    updated_at_ms: int | None = None
    stale: bool = True
    recent_logs: tuple[str, ...] = field(default_factory=tuple)


class Dashboard:
    """Render strategy state at no more than two refreshes per second."""

    def __init__(self, *, force_terminal: bool | None = None) -> None:
        from rich.console import Console

        self.console = Console(force_terminal=force_terminal)

    async def run(self, states: asyncio.Queue[DisplayState], stop: asyncio.Event) -> None:
        """Consume latest snapshots and refresh Rich Live at 2 Hz until shutdown."""
        current: DisplayState | None = None
        with Live(self._render(current), console=self.console, refresh_per_second=2, screen=False) as live:
            while not stop.is_set():
                try:
                    current = await asyncio.wait_for(states.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    live.update(self._render(current), refresh=True)
                    continue
                live.update(self._render(current), refresh=True)

    def _render(self, state: DisplayState | None) -> Group:
        """Build a compact market, signal, risk, position, and log display."""
        if state is None:
            return Group(Panel("Waiting for market data", title="Scalper"))
        mode = state.mode.upper()
        mode_style = "bold red" if mode == "LIVE" else "bold green" if mode == "PAPER" else "bold blue"
        header = Text(f"{mode}  {state.symbol}", style=mode_style)
        market = Table(box=box.SIMPLE, expand=True)
        market.add_column("Price")
        market.add_column("Spread bps")
        market.add_column("OBI")
        market.add_column("CVD slope")
        market.add_column("Data")
        market.add_row(
            self._display(state.price),
            self._display(state.spread_bps),
            self._display(state.obi),
            self._display(state.cvd_slope),
            Text("STALE DATA", style="bold red") if state.stale else Text("FRESH", style="green"),
        )
        signal_text = self._signal_summary(state.signal)
        risk = Table(box=box.SIMPLE, expand=True)
        risk.add_column("Today's PnL")
        risk.add_column("Daily loss used")
        risk.add_column("Loss streak")
        risk.add_column("Cooldown timer")
        remaining = max(0, (state.cooldown_until_ms - (state.updated_at_ms or 0)) // 1000) if state.cooldown_until_ms else 0
        risk.add_row(str(state.today_pnl), f"{state.daily_loss_used_pct:.2f}%", str(state.loss_streak), f"{remaining}s" if remaining else "—")
        positions = Table(box=box.SIMPLE, expand=True, title="Open positions")
        positions.add_column("Symbol")
        positions.add_column("Side")
        positions.add_column("Qty (base)")
        positions.add_column("Entry")
        positions.add_column("Stop")
        positions.add_column("Target")
        positions.add_column("Unrealized")
        for position, mark in state.positions:
            unrealized = self._position_pnl(position, mark)
            positions.add_row(position.symbol, position.side.value.upper(), str(position.quantity), str(position.entry), str(position.stop_loss), str(position.take_profit), self._display(unrealized))
        if not state.positions:
            positions.add_row("—", "—", "—", "—", "—", "—", "—")
        logs = Table(box=box.SIMPLE, expand=True, title="Recent logs")
        logs.add_column("Last 10 lines")
        for message in state.recent_logs[-10:]:
            logs.add_row(message)
        if not state.recent_logs:
            logs.add_row("—")
        return Group(
            Panel(header, title="Mode"),
            Panel(market, title="Market"),
            Panel(signal_text, title="Latest decision"),
            Panel(risk, title="Risk"),
            positions,
            logs,
        )

    @staticmethod
    def _signal_summary(signal: Signal | NoTrade | None) -> str:
        """Format accepted or rejected setup details without losing rejection reasons."""
        if signal is None:
            return "No decision yet"
        if isinstance(signal, Signal):
            return f"{signal.side.value.upper()} score={signal.score}/100 RR={signal.rr} entry={signal.entry} SL={signal.stop_loss} TP={signal.take_profit}\n" + "; ".join(signal.reasons)
        return "NO TRADE: " + "; ".join(signal.reasons)

    @staticmethod
    def _display(value: Any) -> str:
        """Render missing numeric values as unavailable rather than zero."""
        return "unavailable" if value is None else str(value)

    @staticmethod
    def _position_pnl(position: Position, mark: Decimal | None) -> Decimal | None:
        """Calculate directional unrealized PnL in quote units at a mark price."""
        if mark is None:
            return None
        return (mark - position.entry) * position.quantity if position.side.value == "long" else (position.entry - mark) * position.quantity
