"""Hard-gate loss limits, cooldown, connectivity, and restart persistence."""
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from config import RiskConfig, load_config
from core.models import ExchangeMarket, Position, Side, Signal
from core.risk_manager import RiskContext, RiskManager, RiskRejection
from core.storage import Database


NOW = 1_797_168_000_000


def signal() -> Signal:
    return Signal(symbol="BTC/USDT:USDT", side=Side.LONG, entry=Decimal("100"), stop_loss=Decimal("90"), take_profit=Decimal("120"), rr=Decimal("2"), score=90)


def context(now: int = NOW) -> RiskContext:
    return RiskContext(
        equity=Decimal("1000"),
        market=ExchangeMarket(symbol="BTC/USDT:USDT", contract_size=Decimal("1"), amount_step=Decimal("0.01"), price_tick=Decimal("0.01"), min_amount=Decimal("0.01"), min_notional=Decimal("5")),
        open_positions=[], now_ms=now, spread_bps=Decimal("1"),
    )


@pytest.mark.asyncio
async def test_daily_loss_halts_and_persists_after_restart() -> None:
    path = Path(__file__).parent / f".risk_test_{uuid4().hex}.db"
    database = Database(f"sqlite:///{path.as_posix()}")
    try:
        database.initialize()
        config = load_config("config.yaml")
        manager = RiskManager(config, database)
        approved = await manager.approve(signal(), context())
        assert not isinstance(approved, RiskRejection)
        await manager.record_trade_result(Decimal("-30"), timestamp_ms=NOW + 1)

        restarted = RiskManager(config, database)
        rejection = await restarted.approve(signal(), context(NOW + 2))
        assert isinstance(rejection, RiskRejection)
        assert "daily_loss_limit" in rejection.reasons
        assert "daily_loss_halt" in rejection.reasons
        assert restarted.state is not None and restarted.state.trades_today == 1
        assert restarted.state.halted_until > NOW + 2
    finally:
        database.close()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{path}{suffix}")
            if candidate.exists():
                candidate.unlink()


@pytest.mark.asyncio
async def test_consecutive_losses_start_configured_cooldown() -> None:
    config = load_config("config.yaml").model_copy(update={"risk": RiskConfig(max_consecutive_losses=2, cooldown_minutes=30)})
    manager = RiskManager(config)
    await manager.update_unrealized(Decimal("0"), timestamp_ms=NOW, equity=Decimal("1000"))
    await manager.record_trade_result(Decimal("-1"), timestamp_ms=NOW + 1)
    await manager.record_trade_result(Decimal("-1"), timestamp_ms=NOW + 2)
    assert manager.state is not None and manager.state.cooldown_until == NOW + 2 + 30 * 60_000
    result = await manager.approve(signal(), context(NOW + 60_000))
    assert isinstance(result, RiskRejection) and "loss_streak_cooldown" in result.reasons


@pytest.mark.asyncio
async def test_stale_disconnect_spread_and_kill_switch_reject() -> None:
    marker = Path(__file__).parent / f".STOP_test_{uuid4().hex}"
    config = load_config("config.yaml")
    manager = RiskManager(config, kill_switch_path=marker)
    stale = RiskContext(**{**context().__dict__, "data_stale": True, "exchange_connected": False, "spread_bps": Decimal("5")})
    result = await manager.approve(signal(), stale)
    assert isinstance(result, RiskRejection)
    assert {"stale_data", "exchange_disconnected", "spread_too_wide"}.issubset(set(result.reasons))
    marker.write_text("", encoding="utf-8")
    try:
        kill = await manager.approve(signal(), context())
        assert isinstance(kill, RiskRejection) and "kill_switch" in kill.reasons
    finally:
        marker.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_utc_day_rollover_resets_daily_state() -> None:
    manager = RiskManager(load_config("config.yaml"))
    approved = await manager.approve(signal(), context())
    assert not isinstance(approved, RiskRejection)
    await manager.record_trade_result(Decimal("-5"), timestamp_ms=NOW + 10)
    next_day = NOW + 86_400_000
    await manager.update_unrealized(Decimal("0"), timestamp_ms=next_day, equity=Decimal("995"))
    assert manager.state is not None
    assert manager.state.trades_today == 0 and manager.state.realized_pnl == 0
    assert manager.state.start_equity == Decimal("995")


@pytest.mark.asyncio
async def test_pending_limit_orders_reserve_position_slots_and_symbols() -> None:
    manager = RiskManager(load_config("config.yaml"))
    other_position = Position(
        id="eth-open", symbol="ETH/USDT:USDT", side=Side.LONG,
        quantity=Decimal("1"), entry=Decimal("100"), stop_loss=Decimal("90"),
        take_profit=Decimal("120"), opened_at=NOW,
    )
    occupied = RiskContext(**{
        **context().__dict__,
        "open_positions": [other_position],
        "pending_order_symbols": ("SOL/USDT:USDT",),
    })
    rejection = await manager.approve(signal(), occupied)
    assert isinstance(rejection, RiskRejection) and "max_open_positions" in rejection.reasons

    duplicate = RiskContext(**{**context().__dict__, "pending_order_symbols": (signal().symbol,)})
    rejection = await manager.approve(signal(), duplicate)
    assert isinstance(rejection, RiskRejection) and "position_already_open_for_symbol" in rejection.reasons
