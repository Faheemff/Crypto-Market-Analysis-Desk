"""Premium/discount range positioning and configurable UTC killzones."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import time

from core.smc.structure import StructureSnapshot
from core.utils import utc_datetime


@dataclass(frozen=True)
class RangePosition:
    """Price location in the latest confirmed low-to-high dealing range."""

    low: float
    high: float
    equilibrium: float
    price: float
    fraction: float
    discount: bool
    premium: bool


def range_position(price: float, structure: StructureSnapshot) -> RangePosition | None:
    """Return discount/premium using latest confirmed swing low and high."""
    if structure.latest_low is None or structure.latest_high is None:
        return None
    low, high = structure.latest_low.price, structure.latest_high.price
    if high <= low:
        return None
    fraction = (price - low) / (high - low)
    return RangePosition(low, high, (low + high) / 2.0, price, fraction, fraction < 0.5, fraction > 0.5)


def _parse_clock(value: str) -> time:
    """Parse one validated HH:MM killzone boundary."""
    try:
        hour_text, minute_text = value.split(":", 1)
        return time(hour=int(hour_text), minute=int(minute_text))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"invalid UTC clock time: {value!r}") from exc


def in_killzone(timestamp_ms: int, windows_utc: list[str] | tuple[str, ...], *, enabled: bool = True) -> bool:
    """Return whether UTC wall time is inside a configured half-open time window."""
    if not enabled:
        return True
    utc_time = utc_datetime(timestamp_ms).time().replace(tzinfo=None)
    for window in windows_utc:
        try:
            start_text, end_text = window.split("-", 1)
        except ValueError as exc:
            raise ValueError(f"invalid UTC window {window!r}; expected HH:MM-HH:MM") from exc
        start, end = _parse_clock(start_text), _parse_clock(end_text)
        if start <= end and start <= utc_time < end:
            return True
        if start > end and (utc_time >= start or utc_time < end):
            return True
    return False
