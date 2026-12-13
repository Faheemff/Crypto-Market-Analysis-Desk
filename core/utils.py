"""UTC, decimal rounding, and asynchronous retry helpers."""
from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


def utc_now_ms() -> int:
    """Return current UTC time as integer milliseconds since the Unix epoch."""
    return time.time_ns() // 1_000_000


def utc_datetime(timestamp_ms: int) -> datetime:
    """Convert epoch milliseconds to a timezone-aware UTC datetime."""
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)


def utc_day_key(timestamp_ms: int) -> str:
    """Return the UTC calendar date for an epoch-millisecond timestamp."""
    return utc_datetime(timestamp_ms).date().isoformat()


def round_down_step(value: Decimal, step: Decimal) -> Decimal:
    """Round a non-negative quantity down to an exchange amount step."""
    if value < 0 or step <= 0:
        raise ValueError("value must be non-negative and step must be positive")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def round_to_tick(value: Decimal, tick: Decimal) -> Decimal:
    """Round a positive price to the nearest exchange price tick."""
    if value <= 0 or tick <= 0:
        raise ValueError("price and tick must be positive")
    return (value / tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * tick


async def retry_with_backoff(
    operation: Callable[[], Awaitable[T]],
    *,
    attempts: int = 8,
    base_delay: float = 0.5,
    max_delay: float = 30.0,
    jitter: float = 0.2,
) -> T:
    """Retry an async operation with capped exponential delay and random jitter."""
    if attempts < 1 or base_delay < 0 or max_delay < base_delay or jitter < 0:
        raise ValueError("invalid retry policy")
    for attempt in range(attempts):
        try:
            return await operation()
        except asyncio.CancelledError:
            raise
        except Exception:
            if attempt + 1 == attempts:
                raise
            delay = min(max_delay, base_delay * (2**attempt))
            await asyncio.sleep(delay * (1 + random.uniform(-jitter, jitter)))
    raise RuntimeError("unreachable retry state")
