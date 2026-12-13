"""Dashboard snapshot rendering stays readable for missing and present market data."""
from decimal import Decimal

from rich.console import Console

from core.display import Dashboard, DisplayState
from core.models import NoTrade, Position, Side


def test_dashboard_shows_mode_stale_data_position_and_risk_state() -> None:
    position = Position(
        id="position-1",
        symbol="BTC/USDT:USDT",
        side=Side.LONG,
        quantity=Decimal("0.01"),
        entry=Decimal("100"),
        stop_loss=Decimal("90"),
        take_profit=Decimal("120"),
        opened_at=1,
    )
    state = DisplayState(
        symbol=position.symbol,
        mode="paper",
        price=Decimal("101"),
        signal=NoTrade(symbol=position.symbol, reasons=["order_book_unavailable"]),
        positions=((position, Decimal("101")),),
        today_pnl=Decimal("-1.25"),
        daily_loss_used_pct=Decimal("0.13"),
        loss_streak=2,
        cooldown_until_ms=0,
        updated_at_ms=1000,
        stale=True,
        recent_logs=("connected",),
    )
    console = Console(record=True, force_terminal=False, width=120)

    console.print(Dashboard(force_terminal=False)._render(state))
    rendered = console.export_text()

    assert "PAPER" in rendered
    assert "STALE DATA" in rendered
    assert "order_book_unavailable" in rendered
    assert "BTC/USDT:USDT" in rendered
    assert "Today's PnL" in rendered
    assert "connected" in rendered
