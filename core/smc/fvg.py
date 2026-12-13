"""Three-candle fair-value-gap detection, size filtering, and fill tracking."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from core.models import Candle, Side


@dataclass(frozen=True)
class FvgZone:
    """An imbalance interval with fill measured from its first revisit edge."""

    side: Side
    low: float
    high: float
    size: float
    created_index: int
    fill_pct: float
    fully_filled: bool
    first_retest_index: int | None

    @property
    def tradable(self) -> bool:
        """A FVG remains open until fully filled."""
        return not self.fully_filled


def find_fvgs(candles: list[Candle], atr_values: list[float] | tuple[float, ...], *, min_size_atr: float = 0.2) -> list[FvgZone]:
    """Find closed-candle FVGs and track later fill percentage using wick extremes."""
    if len(atr_values) != len(candles):
        raise ValueError("ATR values must match the candle count")
    if min_size_atr < 0:
        raise ValueError("min_size_atr must be non-negative")
    zones: list[FvgZone] = []
    for index in range(2, len(candles)):
        atr_value = float(atr_values[index])
        if not isfinite(atr_value) or atr_value <= 0:
            continue
        two_back, current = candles[index - 2], candles[index]
        bullish_low, bullish_high = float(two_back.high), float(current.low)
        bearish_low, bearish_high = float(current.high), float(two_back.low)
        candidates: list[tuple[Side, float, float]] = []
        if bullish_low < bullish_high:
            candidates.append((Side.LONG, bullish_low, bullish_high))
        if bearish_low < bearish_high:
            candidates.append((Side.SHORT, bearish_low, bearish_high))
        for side, low, high in candidates:
            size = high - low
            if size < min_size_atr * atr_value:
                continue
            fill = 0.0
            first_retest: int | None = None
            for later_index in range(index + 1, len(candles)):
                later = candles[later_index]
                touched = float(later.low) <= high and float(later.high) >= low
                if side == Side.LONG and float(later.low) < high:
                    penetration = min(size, max(0.0, high - float(later.low)))
                    fill = max(fill, penetration / size * 100)
                elif side == Side.SHORT and float(later.high) > low:
                    penetration = min(size, max(0.0, float(later.high) - low))
                    fill = max(fill, penetration / size * 100)
                if first_retest is None and touched:
                    first_retest = later_index
                if fill >= 100:
                    fill = 100.0
                    break
            zones.append(FvgZone(side, low, high, size, index, fill, fill >= 100, first_retest))
    return zones
