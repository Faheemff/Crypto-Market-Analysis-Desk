"""Order-block identification and closed-candle lifecycle state."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from math import isfinite

from core.models import Candle, Side
from core.smc.structure import StructureBreak


class ZoneStatus(StrEnum):
    FRESH = "fresh"
    TESTED = "tested"
    MITIGATED = "mitigated"
    EXPIRED = "expired"


@dataclass(frozen=True)
class OrderBlock:
    """Wick-inclusive last opposing candle before an impulsive BOS."""

    side: Side
    low: float
    high: float
    source_index: int
    created_at_index: int
    status: ZoneStatus
    displacement_index: int
    displacement_by_body: bool
    displacement_by_fvg: bool
    tested_at_index: int | None = None

    @property
    def tradable(self) -> bool:
        """Only fresh and tested blocks remain valid for entries."""
        return self.status in (ZoneStatus.FRESH, ZoneStatus.TESTED)


def _leaves_fvg(candles: list[Candle], index: int, side: Side) -> bool:
    """Check whether the displacement candle creates a three-candle FVG."""
    if index < 2:
        return False
    if side == Side.LONG:
        return float(candles[index - 2].high) < float(candles[index].low)
    return float(candles[index - 2].low) > float(candles[index].high)


def order_block_state(candles: list[Candle], source_index: int, side: Side, max_age_candles: int) -> tuple[ZoneStatus, int | None]:
    """Advance a block from FRESH to TESTED/MITIGATED/EXPIRED using later closes."""
    if max_age_candles < 1:
        raise ValueError("max_age_candles must be positive")
    zone = candles[source_index]
    status = ZoneStatus.FRESH
    tested_at: int | None = None
    for index in range(source_index + 1, len(candles)):
        if index - source_index > max_age_candles:
            return ZoneStatus.EXPIRED, tested_at
        candle = candles[index]
        if side == Side.LONG and float(candle.close) < float(zone.low):
            return ZoneStatus.MITIGATED, tested_at
        if side == Side.SHORT and float(candle.close) > float(zone.high):
            return ZoneStatus.MITIGATED, tested_at
        touched = float(candle.low) <= float(zone.high) and float(candle.high) >= float(zone.low)
        if touched and status == ZoneStatus.FRESH:
            status = ZoneStatus.TESTED
            tested_at = index
    return status, tested_at


def find_order_blocks(candles: list[Candle], breaks: list[StructureBreak] | tuple[StructureBreak, ...], atr_values: list[float] | tuple[float, ...], *, max_age_candles: int, displacement_atr: float = 1.5) -> list[OrderBlock]:
    """Find the last opposing candle before each BOS with body or FVG displacement."""
    if len(atr_values) != len(candles):
        raise ValueError("ATR values must match the candle count")
    if displacement_atr <= 0:
        raise ValueError("displacement_atr must be positive")
    blocks: list[OrderBlock] = []
    for structure_break in breaks:
        if structure_break.kind.value != "bos":
            continue
        index = structure_break.index
        if not 0 <= index < len(candles):
            continue
        candle = candles[index]
        side = structure_break.side
        body = abs(float(candle.close) - float(candle.open))
        atr_value = float(atr_values[index])
        by_body = isfinite(atr_value) and atr_value > 0 and body >= displacement_atr * atr_value
        by_fvg = _leaves_fvg(candles, index, side)
        if not by_body and not by_fvg:
            continue
        opposing = [
            candidate
            for candidate in range(index - 1, -1, -1)
            if (float(candles[candidate].close) < float(candles[candidate].open) if side == Side.LONG else float(candles[candidate].close) > float(candles[candidate].open))
        ]
        if not opposing:
            continue
        source = opposing[0]
        status, tested_at = order_block_state(candles, source, side, max_age_candles)
        blocks.append(OrderBlock(side, float(candles[source].low), float(candles[source].high), source, index, status, index, by_body, by_fvg, tested_at))
    return blocks
