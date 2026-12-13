"""Displacement, wick-inclusive zone, and order-block lifecycle."""
from decimal import Decimal

from core.models import Candle, Side
from core.smc.order_blocks import ZoneStatus, find_order_blocks, order_block_state
from core.smc.structure import BreakKind, StructureBreak


def candle(index, open_, high, low, close):
    return Candle(timestamp=index * 60_000, open=Decimal(str(open_)), high=Decimal(str(high)), low=Decimal(str(low)), close=Decimal(str(close)), volume=Decimal(1))


def test_bullish_block_uses_last_bearish_candle_and_wicks() -> None:
    data = [candle(0, 10, 11, 9, 9.5), candle(1, 9.5, 10, 9, 9.8), candle(2, 10, 11, 9, 9.5), candle(3, 10, 13, 10, 12)]
    breaks = [StructureBreak(3, 11, Side.LONG, BreakKind.BOS)]
    blocks = find_order_blocks(data, breaks, [1, 1, 1, 1], max_age_candles=10, displacement_atr=1.5)
    assert len(blocks) == 1
    assert blocks[0].source_index == 2
    assert (blocks[0].low, blocks[0].high) == (9, 11)
    assert blocks[0].displacement_by_body


def test_order_block_fresh_tested_mitigated_and_expired() -> None:
    zone = [candle(0, 10, 11, 9, 9.5), candle(1, 10, 11, 9.5, 10.5)]
    assert order_block_state(zone, 0, Side.LONG, 5) == (ZoneStatus.TESTED, 1)
    mitigated = zone + [candle(2, 9, 9.5, 8, 8.5)]
    assert order_block_state(mitigated, 0, Side.LONG, 5)[0] == ZoneStatus.MITIGATED
    expired = zone + [candle(2, 12, 13, 11, 12), candle(3, 12, 13, 11, 12)]
    assert order_block_state(expired, 0, Side.LONG, 2)[0] == ZoneStatus.EXPIRED
