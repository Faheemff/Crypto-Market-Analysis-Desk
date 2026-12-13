"""Equal swing pools and wick-and-close liquidity sweeps."""
from decimal import Decimal

from core.models import Candle, Side
from core.smc.liquidity import LiquidityPool, detect_sweeps, find_liquidity_pools
from core.smc.structure import SwingPoint


def candle(index, high, low, close):
    return Candle(timestamp=index * 60_000, open=Decimal(str(close)), high=Decimal(str(high)), low=Decimal(str(low)), close=Decimal(str(close)), volume=Decimal(1))


def test_equal_highs_form_pool_with_atr_tolerance() -> None:
    swings = [SwingPoint(1, 2, 100, "high"), SwingPoint(5, 6, 100.05, "high"), SwingPoint(3, 4, 90, "low")]
    pools = find_liquidity_pools(swings, [1] * 8, swing_lookback=1)
    assert len(pools) == 1
    assert pools[0].kind == "high" and pools[0].swing_indices == (1, 5)
    assert pools[0].level == 100.025


def test_bullish_low_sweep_requires_close_back_inside() -> None:
    low_pool = LiquidityPool("low", 95, (0, 1), 2, 0.1)
    data = [candle(0, 98, 96, 97), candle(1, 98, 96, 97), candle(2, 98, 96, 97), candle(3, 97, 94, 96), candle(4, 96, 93, 94)]
    sweeps = detect_sweeps(data, [low_pool])
    assert len(sweeps) == 1
    assert sweeps[0].index == 3 and sweeps[0].side == Side.LONG
