"""Order-book imbalance, spread, and rolling taker-volume pressure."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from core.models import Side
from core.utils import utc_now_ms


@dataclass(frozen=True)
class BookMetrics:
    """Top-of-book liquidity metrics; unavailable fields cause strategy rejection."""

    available: bool
    obi: Decimal | None
    spread_bps: Decimal | None
    reason: str | None = None


@dataclass(frozen=True)
class CvdMetrics:
    """Recent signed taker volume and its change across the rolling window."""

    available: bool
    cumulative_volume: Decimal
    slope: Decimal
    trades_used: int


@dataclass(frozen=True)
class MicrostructureMetrics:
    """Combined book, spread, and recent CVD values for one decision time."""

    available: bool
    obi: Decimal | None
    spread_bps: Decimal | None
    cvd: Decimal
    cvd_slope: Decimal
    reason: str | None = None


def order_book_metrics(order_book: dict[str, Any] | None, depth_levels: int) -> BookMetrics:
    """Compute OBI and spread bps from top N bid and ask levels."""
    if depth_levels < 1:
        raise ValueError("depth_levels must be positive")
    if not order_book:
        return BookMetrics(False, None, None, "order_book_unavailable")
    bids = order_book.get("bids") or []
    asks = order_book.get("asks") or []
    if not bids or not asks:
        return BookMetrics(False, None, None, "partial_order_book")
    try:
        bid_qty = sum((Decimal(str(level[1])) for level in bids[:depth_levels]), Decimal("0"))
        ask_qty = sum((Decimal(str(level[1])) for level in asks[:depth_levels]), Decimal("0"))
        best_bid = Decimal(str(bids[0][0]))
        best_ask = Decimal(str(asks[0][0]))
    except (IndexError, TypeError, ValueError, ArithmeticError):
        return BookMetrics(False, None, None, "malformed_order_book")
    if bid_qty < 0 or ask_qty < 0 or bid_qty + ask_qty <= 0 or best_bid <= 0 or best_ask <= best_bid:
        return BookMetrics(False, None, None, "invalid_order_book_levels")
    obi = (bid_qty - ask_qty) / (bid_qty + ask_qty)
    midpoint = (best_bid + best_ask) / 2
    spread_bps = (best_ask - best_bid) / midpoint * Decimal("10000")
    return BookMetrics(True, obi, spread_bps)


def cvd_metrics(trades: list[dict[str, Any]], window_sec: int, now_ms: int | None = None) -> CvdMetrics:
    """Sum signed amounts in a rolling window; buys are positive and sells negative."""
    if window_sec < 1:
        raise ValueError("window_sec must be positive")
    current = now_ms if now_ms is not None else utc_now_ms()
    cutoff = current - window_sec * 1000
    signed = Decimal("0")
    count = 0
    for trade in trades:
        timestamp = trade.get("timestamp")
        side = trade.get("side")
        amount = trade.get("amount")
        if timestamp is None or amount is None or int(timestamp) < cutoff or int(timestamp) > current:
            continue
        quantity = Decimal(str(amount))
        if quantity < 0:
            continue
        if side == "buy":
            signed += quantity
        elif side == "sell":
            signed -= quantity
        else:
            continue
        count += 1
    return CvdMetrics(count > 0, signed, signed, count)


def combine_metrics(order_book: dict[str, Any] | None, trades: list[dict[str, Any]], *, depth_levels: int, cvd_window_sec: int, now_ms: int | None = None) -> MicrostructureMetrics:
    """Combine book and CVD state, preserving explicit unavailability reasons."""
    book = order_book_metrics(order_book, depth_levels)
    cvd = cvd_metrics(trades, cvd_window_sec, now_ms)
    if not book.available:
        return MicrostructureMetrics(False, None, None, cvd.cumulative_volume, cvd.slope, book.reason)
    if not cvd.available:
        return MicrostructureMetrics(False, book.obi, book.spread_bps, cvd.cumulative_volume, cvd.slope, "cvd_unavailable")
    return MicrostructureMetrics(True, book.obi, book.spread_bps, cvd.cumulative_volume, cvd.slope)


def direction_agrees(metrics: MicrostructureMetrics, side: Side, *, obi_threshold: Decimal, max_spread_bps: Decimal) -> tuple[bool, str | None]:
    """Apply side-specific OBI/CVD thresholds and reject unavailable or wide-spread data."""
    if not metrics.available or metrics.obi is None or metrics.spread_bps is None:
        return False, metrics.reason or "microstructure_unavailable"
    if metrics.spread_bps > max_spread_bps:
        return False, "spread_too_wide"
    if side == Side.LONG and metrics.obi < obi_threshold:
        return False, "obi_not_bullish"
    if side == Side.LONG and metrics.cvd_slope < 0:
        return False, "cvd_not_bullish"
    if side == Side.SHORT and metrics.obi > -obi_threshold:
        return False, "obi_not_bearish"
    if side == Side.SHORT and metrics.cvd_slope > 0:
        return False, "cvd_not_bearish"
    return True, None
