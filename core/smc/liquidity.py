"""Equal-swing liquidity pools and wick-through/close-back sweeps."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from core.models import Candle, Side
from core.smc.structure import SwingPoint


@dataclass(frozen=True)
class LiquidityPool:
    """Two or more confirmed equal swing prices forming resting liquidity."""

    kind: str
    level: float
    swing_indices: tuple[int, ...]
    confirmed_at: int
    tolerance: float


@dataclass(frozen=True)
class LiquiditySweep:
    """A sweep wick beyond a pool followed by a close back inside."""

    index: int
    pool: LiquidityPool
    side: Side
    wick_extreme: float


def find_liquidity_pools(swings: list[SwingPoint] | tuple[SwingPoint, ...], atr_values: list[float] | tuple[float, ...], *, swing_lookback: int, tolerance_atr: float = 0.1) -> list[LiquidityPool]:
    """Group confirmed equal highs/lows within 0.1 ATR into liquidity pools."""
    if swing_lookback < 1 or tolerance_atr < 0:
        raise ValueError("invalid swing or tolerance configuration")
    pools: list[LiquidityPool] = []
    for kind in ("high", "low"):
        clusters: list[list[SwingPoint]] = []
        for point in sorted((item for item in swings if item.kind == kind), key=lambda item: item.index):
            atr_value = float(atr_values[point.index]) if point.index < len(atr_values) else float("nan")
            if not isfinite(atr_value) or atr_value <= 0:
                continue
            tolerance = tolerance_atr * atr_value
            matching = next((cluster for cluster in clusters if abs(point.price - sum(item.price for item in cluster) / len(cluster)) <= tolerance), None)
            if matching is None:
                clusters.append([point])
            else:
                matching.append(point)
        for cluster in clusters:
            if len(cluster) >= 2:
                prices = [point.price for point in cluster]
                tol = max(tolerance_atr * float(atr_values[point.index]) for point in cluster)
                pools.append(LiquidityPool(kind, sum(prices) / len(prices), tuple(point.index for point in cluster), max(point.index + swing_lookback for point in cluster), tol))
    return sorted(pools, key=lambda pool: (pool.confirmed_at, pool.kind))


def detect_sweeps(candles: list[Candle], pools: list[LiquidityPool] | tuple[LiquidityPool, ...]) -> list[LiquiditySweep]:
    """Detect low-pool bullish or high-pool bearish sweeps using wick and close."""
    sweeps: list[LiquiditySweep] = []
    for pool in pools:
        for index in range(pool.confirmed_at + 1, len(candles)):
            candle = candles[index]
            if pool.kind == "low" and float(candle.low) < pool.level < float(candle.close):
                sweeps.append(LiquiditySweep(index, pool, Side.LONG, float(candle.low)))
            elif pool.kind == "high" and float(candle.high) > pool.level > float(candle.close):
                sweeps.append(LiquiditySweep(index, pool, Side.SHORT, float(candle.high)))
    return sweeps
