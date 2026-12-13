"""Order-book and rolling trade-pressure rules."""
from decimal import Decimal

from core.microstructure import combine_metrics, cvd_metrics, direction_agrees, order_book_metrics
from core.models import Side


def test_order_book_imbalance_and_spread() -> None:
    book = {"bids": [[100, 4], [99.99, 2]], "asks": [[100.02, 1], [100.03, 1]]}
    metrics = order_book_metrics(book, 2)
    assert metrics.available
    assert metrics.obi == Decimal("0.5")
    assert metrics.spread_bps == (Decimal("0.02") / Decimal("100.01") * Decimal("10000"))


def test_empty_partial_and_malformed_books_are_unavailable() -> None:
    assert order_book_metrics(None, 10).reason == "order_book_unavailable"
    assert order_book_metrics({"bids": [[100, 2]], "asks": []}, 10).reason == "partial_order_book"
    assert order_book_metrics({"bids": [[100]], "asks": [[101, 2]]}, 10).reason == "malformed_order_book"


def test_cvd_rolling_window_and_side_agreement() -> None:
    now = 10_000
    trades = [
        {"timestamp": 9_500, "side": "buy", "amount": "2"},
        {"timestamp": 9_700, "side": "sell", "amount": "0.5"},
        {"timestamp": 8_000, "side": "sell", "amount": "5"},
    ]
    cvd = cvd_metrics(trades, 1, now)
    assert cvd.available and cvd.cumulative_volume == Decimal("1.5") and cvd.slope == Decimal("1.5")
    metrics = combine_metrics(
        {"bids": [[100, 4]], "asks": [[100.02, 1]]},
        trades,
        depth_levels=1,
        cvd_window_sec=1,
        now_ms=now,
    )
    assert direction_agrees(metrics, Side.LONG, obi_threshold=Decimal("0.15"), max_spread_bps=Decimal("3")) == (True, None)
    assert direction_agrees(metrics, Side.SHORT, obi_threshold=Decimal("0.15"), max_spread_bps=Decimal("3")) == (False, "obi_not_bearish")
    wide = order_book_metrics({"bids": [[100, 4]], "asks": [[100.1, 1]]}, 1)
    from core.microstructure import MicrostructureMetrics
    wide_metrics = MicrostructureMetrics(True, wide.obi, wide.spread_bps, Decimal("1"), Decimal("1"))
    assert direction_agrees(wide_metrics, Side.LONG, obi_threshold=Decimal("0.15"), max_spread_bps=Decimal("3")) == (False, "spread_too_wide")
