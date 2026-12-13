"""Non-repainting swing, trend, BOS, and CHoCH detection on closed candles."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from core.models import Candle, Side


class Trend(StrEnum):
    BULLISH = "bullish"
    BEARISH = "bearish"
    RANGING = "ranging"


class BreakKind(StrEnum):
    BOS = "bos"
    CHOCH = "choch"


@dataclass(frozen=True)
class SwingPoint:
    """A confirmed pivot and the candle index at which it became knowable."""

    index: int
    confirmed_at: int
    price: float
    kind: str


@dataclass(frozen=True)
class StructureBreak:
    """A close beyond a confirmed swing level, classified against prior trend."""

    index: int
    level: float
    side: Side
    kind: BreakKind


@dataclass(frozen=True)
class StructureSnapshot:
    """Latest confirmed structure state and all breaks visible at the current close."""

    trend: Trend
    swings: tuple[SwingPoint, ...]
    breaks: tuple[StructureBreak, ...]
    latest_high: SwingPoint | None
    latest_low: SwingPoint | None


def detect_swings(candles: list[Candle], lookback: int) -> list[SwingPoint]:
    """Return strict swing highs/lows confirmed only after `lookback` right candles."""
    if lookback < 1:
        raise ValueError("lookback must be positive")
    points: list[SwingPoint] = []
    for index in range(lookback, len(candles) - lookback):
        left = candles[index - lookback : index]
        right = candles[index + 1 : index + lookback + 1]
        high = float(candles[index].high)
        low = float(candles[index].low)
        if all(high > float(item.high) for item in (*left, *right)):
            points.append(SwingPoint(index, index + lookback, high, "high"))
        if all(low < float(item.low) for item in (*left, *right)):
            points.append(SwingPoint(index, index + lookback, low, "low"))
    return sorted(points, key=lambda point: (point.index, point.kind))


def trend_from_swings(swings: list[SwingPoint] | tuple[SwingPoint, ...], through_index: int | None = None) -> Trend:
    """Classify HH+HL as bullish, LH+LL as bearish, and all other sequences as ranging."""
    visible = [point for point in swings if through_index is None or point.confirmed_at <= through_index]
    highs = [point for point in visible if point.kind == "high"][-2:]
    lows = [point for point in visible if point.kind == "low"][-2:]
    if len(highs) < 2 or len(lows) < 2:
        return Trend.RANGING
    if highs[-1].price > highs[-2].price and lows[-1].price > lows[-2].price:
        return Trend.BULLISH
    if highs[-1].price < highs[-2].price and lows[-1].price < lows[-2].price:
        return Trend.BEARISH
    return Trend.RANGING


def detect_breaks(candles: list[Candle], swings: list[SwingPoint]) -> list[StructureBreak]:
    """Detect first close crossings of the latest confirmed high or low swing."""
    breaks: list[StructureBreak] = []
    for index, candle in enumerate(candles):
        visible = [point for point in swings if point.confirmed_at <= index]
        highs = [point for point in visible if point.kind == "high"]
        lows = [point for point in visible if point.kind == "low"]
        if index == 0:
            continue
        current_close = float(candle.close)
        previous_close = float(candles[index - 1].close)
        trend = trend_from_swings(visible)
        if highs and previous_close <= highs[-1].price < current_close:
            side = Side.LONG
            kind = BreakKind.CHOCH if trend == Trend.BEARISH else BreakKind.BOS
            breaks.append(StructureBreak(index, highs[-1].price, side, kind))
        if lows and current_close < lows[-1].price <= previous_close:
            side = Side.SHORT
            kind = BreakKind.CHOCH if trend == Trend.BULLISH else BreakKind.BOS
            breaks.append(StructureBreak(index, lows[-1].price, side, kind))
    return breaks


def analyze_structure(candles: list[Candle], lookback: int) -> StructureSnapshot:
    """Build structure using only swings confirmed by the final closed candle."""
    swings = detect_swings(candles, lookback)
    breaks = detect_breaks(candles, swings)
    confirmed = [point for point in swings if point.confirmed_at < len(candles)]
    highs = [point for point in confirmed if point.kind == "high"]
    lows = [point for point in confirmed if point.kind == "low"]
    return StructureSnapshot(trend_from_swings(confirmed), tuple(confirmed), tuple(breaks), highs[-1] if highs else None, lows[-1] if lows else None)
