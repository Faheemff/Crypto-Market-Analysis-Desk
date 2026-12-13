"""FVG size threshold and fill tracking."""
from decimal import Decimal

from core.models import Candle, Side
from core.smc.fvg import find_fvgs


def candle(index, open_, high, low, close):
    return Candle(timestamp=index * 60_000, open=Decimal(str(open_)), high=Decimal(str(high)), low=Decimal(str(low)), close=Decimal(str(close)), volume=Decimal(1))


def test_bullish_fvg_tracks_partial_and_full_fill() -> None:
    data = [candle(0, 9, 10, 8, 9), candle(1, 10, 11, 9, 10), candle(2, 12.5, 13, 12, 12.5), candle(3, 12, 13, 11, 12), candle(4, 11, 12, 9, 10)]
    zones = find_fvgs(data, [1, 1, 1, 1, 1], min_size_atr=0.2)
    assert len(zones) == 1
    zone = zones[0]
    assert zone.side == Side.LONG and (zone.low, zone.high) == (10, 12)
    assert zone.fill_pct == 100 and zone.fully_filled and zone.first_retest_index == 3


def test_small_gap_is_ignored_and_unfilled_gap_stays_open() -> None:
    data = [candle(0, 9, 10, 8, 9), candle(1, 10, 11, 9, 10), candle(2, 10.1, 10.5, 10.05, 10.2)]
    assert find_fvgs(data, [1, 1, 1], min_size_atr=0.2) == []
    zones = find_fvgs(data, [0.1, 0.1, 0.1], min_size_atr=0.2)
    assert zones and not zones[0].fully_filled and zones[0].fill_pct == 0
