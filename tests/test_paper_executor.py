"""Paper entry, conservative fills, protection, fees, and both-side PnL."""
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from config import FeesConfig, load_config
from core.executor import PaperExecutor
from core.models import ApprovedOrder, OrderType, Side
from core.portfolio import directional_pnl
from core.storage import Database


def approved(side: Side, *, order_type: OrderType = OrderType.MARKET, client_id: str = "order-1") -> ApprovedOrder:
    return ApprovedOrder(
        client_order_id=client_id,
        symbol="BTC/USDT:USDT",
        side=side,
        order_type=order_type,
        quantity=Decimal("1"),
        entry=Decimal("100"),
        stop_loss=Decimal("90") if side == Side.LONG else Decimal("110"),
        take_profit=Decimal("120") if side == Side.LONG else Decimal("80"),
        approval_id=f"approval-{client_id}",
        risk_amount=Decimal("10"),
        base_quantity=Decimal("1"),
        contract_size=Decimal("1"),
        effective_risk=Decimal("10"),
    )


def zero_cost_config():
    config = load_config("config.yaml")
    return config.model_copy(update={"fees": FeesConfig(taker_bps=0, maker_bps=0, slippage_bps=0)})


@pytest.mark.asyncio
async def test_market_pnl_formulas_for_long_and_short() -> None:
    assert directional_pnl(Side.LONG, Decimal("100"), Decimal("120"), Decimal("1")) == Decimal("20")
    assert directional_pnl(Side.SHORT, Decimal("100"), Decimal("80"), Decimal("1")) == Decimal("20")
    for side, close_price in ((Side.LONG, Decimal("110")), (Side.SHORT, Decimal("90"))):
        executor = PaperExecutor(zero_cost_config())
        entry_bid, entry_ask = (Decimal("99.99"), Decimal("100")) if side == Side.LONG else (Decimal("100"), Decimal("100.01"))
        await executor.on_price_tick("BTC/USDT:USDT", entry_bid, entry_ask, Decimal("100"))
        position = await executor.open_position(approved(side, client_id=f"{side.value}-open"))
        assert position is not None and position.stop_loss > 0
        exit_bid, exit_ask = (Decimal("110"), Decimal("110.01")) if side == Side.LONG else (Decimal("89.99"), Decimal("90"))
        await executor.on_price_tick(position.symbol, exit_bid, exit_ask, close_price)
        closed = await executor.close_position(position.id, "pnl_test")
        assert closed.realized_pnl == Decimal("10")


@pytest.mark.asyncio
async def test_limit_requires_positive_volume_and_trade_through() -> None:
    executor = PaperExecutor(zero_cost_config())
    order = approved(Side.LONG, order_type=OrderType.LIMIT)
    assert await executor.open_position(order) is None
    assert await executor.on_trade(order.symbol, Decimal("100"), Decimal("1")) == []
    assert await executor.on_trade(order.symbol, Decimal("99"), Decimal("0")) == []
    filled = await executor.on_trade(order.symbol, Decimal("99"), Decimal("0.01"))
    assert len(filled) == 1
    assert filled[0].entry == Decimal("100") and filled[0].stop_loss == Decimal("90")


@pytest.mark.asyncio
async def test_same_candle_sl_and_tp_hit_assumes_stop_first() -> None:
    executor = PaperExecutor(load_config("config.yaml"))
    await executor.on_price_tick("BTC/USDT:USDT", Decimal("99.99"), Decimal("100"), Decimal("100"))
    position = await executor.open_position(approved(Side.LONG, client_id="dual-hit"))
    assert position is not None
    closed = await executor.on_candle(position.symbol, Decimal("121"), Decimal("89"), Decimal("100"), timestamp_ms=position.opened_at + 60_000)
    assert len(closed) == 1
    assert closed[0].exit_price < closed[0].stop_loss
    assert closed[0].realized_pnl < 0


@pytest.mark.asyncio
async def test_fees_slippage_and_idempotent_client_id() -> None:
    executor = PaperExecutor(load_config("config.yaml"))
    await executor.on_price_tick("BTC/USDT:USDT", Decimal("99.99"), Decimal("100"), Decimal("100"))
    position = await executor.open_position(approved(Side.LONG, client_id="idempotent"))
    assert position is not None and position.entry > Decimal("100") and position.fees > 0
    with pytest.raises(ValueError, match="duplicate"):
        await executor.open_position(approved(Side.LONG, client_id="idempotent"))
    await executor.on_price_tick(position.symbol, Decimal("110"), Decimal("110.01"), Decimal("110"))
    closed = await executor.close_position(position.id, "test_close")
    assert closed.exit_price < Decimal("110")
    assert closed.fees > position.fees


@pytest.mark.asyncio
async def test_open_protected_position_survives_executor_restart() -> None:
    path = Path(__file__).parent / f".paper_test_{uuid4().hex}.db"
    database = Database(f"sqlite:///{path.as_posix()}")
    try:
        database.initialize()
        executor = PaperExecutor(zero_cost_config(), database=database)
        await executor.on_price_tick("BTC/USDT:USDT", Decimal("99.99"), Decimal("100"), Decimal("100"))
        opened = await executor.open_position(approved(Side.LONG, client_id="persisted-position"))
        assert opened is not None

        restarted = PaperExecutor(zero_cost_config(), database=database)
        positions = await restarted.get_positions()
        assert len(positions) == 1
        assert positions[0].id == opened.id and positions[0].stop_loss == Decimal("90")
        await executor.on_price_tick(opened.symbol, Decimal("89"), Decimal("89.01"), Decimal("89"))
        assert database.load_open_positions() == []
    finally:
        database.close()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{path}{suffix}")
            if candidate.exists():
                candidate.unlink()
