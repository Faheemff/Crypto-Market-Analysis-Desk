"""Confirmed swings and close-only structure breaks."""
from decimal import Decimal

from core.models import Candle, Side
from core.smc.structure import BreakKind, Trend, analyze_structure, detect_breaks, detect_swings, trend_from_swings


def candles(highs, lows, closes=None):
    if closes is None:
        closes = [(high + low) / 2 for high, low in zip(highs, lows)]
    return [Candle(timestamp=i * 60_000, open=Decimal(str(close)), high=Decimal(str(high)), low=Decimal(str(low)), close=Decimal(str(close)), volume=Decimal(1)) for i, (high, low, close) in enumerate(zip(highs, lows, closes))]


def test_swing_confirmation_waits_for_right_hand_closes() -> None:
    data = candles([2, 5, 3], [1, 2, 2])
    assert detect_swings(data[:2], 1) == []
    swings = detect_swings(data, 1)
    assert [(item.index, item.confirmed_at, item.kind) for item in swings] == [(1, 2, "high")]


def test_higher_highs_and_higher_lows_are_bullish() -> None:
    data = candles([2, 4, 3, 2, 5, 3, 2, 6, 3, 2], [1, 2, 2, 0.5, 2, 2, 0.75, 2, 2, 1])
    snapshot = analyze_structure(data, 1)
    assert snapshot.trend == Trend.BULLISH
    assert snapshot.latest_high is not None and snapshot.latest_high.price == 6
    assert snapshot.latest_low is not None and snapshot.latest_low.price == 0.75


def test_bos_requires_a_close_beyond_confirmed_swing() -> None:
    data = candles([2, 5, 3, 6, 4], [1, 2, 2, 3, 3], [1.5, 4, 2.5, 5.5, 3.5])
    swings = detect_swings(data, 1)
    breaks = detect_breaks(data, swings)
    assert any(item.index == 3 and item.side == Side.LONG and item.kind == BreakKind.BOS for item in breaks)

    wick_only = candles([2, 5, 3, 6], [1, 2, 2, 3], [1.5, 4, 2.5, 3.9])
    assert detect_breaks(wick_only, detect_swings(wick_only, 1)) == []


def test_trend_needs_both_swing_sequences() -> None:
    assert trend_from_swings([]) == Trend.RANGING
