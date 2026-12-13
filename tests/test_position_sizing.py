"""Numerical sizing, contract conversion, precision, and leverage limits."""
from decimal import Decimal

import pytest

from config import FeesConfig, RiskConfig, load_config
from core.models import ExchangeMarket, OrderType, Side, Signal
from core.risk_manager import RiskContext, RiskManager, RiskRejection


def _signal(entry: int, stop: float, target: float) -> Signal:
    side = Side.LONG if stop < entry else Side.SHORT
    rr = Decimal(str(abs(target - entry))) / Decimal(str(abs(entry - stop)))
    return Signal(symbol="BTC/USDT:USDT", side=side, entry=Decimal(entry), stop_loss=Decimal(str(stop)), take_profit=Decimal(str(target)), rr=rr, score=90)


def _context(equity: str, *, contract_size: str, amount_step: str, min_amount: str = "0.1", min_notional: str = "5") -> RiskContext:
    market = ExchangeMarket(symbol="BTC/USDT:USDT", contract_size=Decimal(contract_size), amount_step=Decimal(amount_step), price_tick=Decimal("0.01"), min_amount=Decimal(min_amount), min_notional=Decimal(min_notional))
    return RiskContext(equity=Decimal(equity), market=market, open_positions=[], spread_bps=Decimal("1"), now_ms=1_797_168_000_000)


@pytest.mark.asyncio
async def test_contract_size_and_step_round_down_with_hand_calculation() -> None:
    config = load_config("config.yaml").model_copy(update={"fees": FeesConfig(taker_bps=0, maker_bps=0, slippage_bps=0)})
    result = await RiskManager(config).approve(_signal(100, 90, 120), _context("1000", contract_size="0.25", amount_step="1"))
    assert not isinstance(result, RiskRejection)
    # $10 risk / $10 stop = 1 BTC, then 1 BTC / 0.25 BTC per contract = 4 contracts.
    assert result.quantity == Decimal("4")
    assert result.base_quantity == Decimal("1")
    assert result.effective_risk == Decimal("10")


@pytest.mark.asyncio
async def test_contract_amount_rounds_down_to_loaded_step() -> None:
    config = load_config("config.yaml").model_copy(update={"fees": FeesConfig(taker_bps=0, maker_bps=0, slippage_bps=0)})
    result = await RiskManager(config).approve(_signal(100, 90, 120), _context("1000", contract_size="0.25", amount_step="1.5"))
    assert not isinstance(result, RiskRejection)
    assert result.quantity == Decimal("3.0")
    assert result.base_quantity == Decimal("0.750")
    assert result.base_quantity * Decimal("10") <= result.risk_amount


@pytest.mark.asyncio
async def test_size_below_minimum_and_leverage_cap_rejections() -> None:
    config = load_config("config.yaml").model_copy(update={"fees": FeesConfig(taker_bps=0, maker_bps=0, slippage_bps=0)})
    too_small = await RiskManager(config).approve(_signal(100, 90, 120), _context("1000", contract_size="1", amount_step="0.1", min_amount="2"))
    assert isinstance(too_small, RiskRejection) and too_small.reasons == ("size_below_min",)

    large_risk = config.model_copy(update={"risk": RiskConfig(risk_per_trade_pct=50, min_rr=2)})
    capped = await RiskManager(large_risk).approve(_signal(100, 99.9, 100.2), _context("100", contract_size="1", amount_step="0.001"))
    assert not isinstance(capped, RiskRejection)
    assert capped.base_quantity == Decimal("5.000")
    assert capped.base_quantity * capped.entry <= Decimal("500")
