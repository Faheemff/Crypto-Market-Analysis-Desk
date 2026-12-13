"""Persistent no-repaint decision and outcome tracking."""
from __future__ import annotations

from multi_chart.storage import SignalStore


def _decision(side="BUY", candle_ts=1_700_000_000_000):
    return {
        "symbol": "BTC/USDT", "timeframe": "1m", "side": side, "score": 82,
        "entry": 100.0 if side == "BUY" else 100.0,
        "stop_loss": 95.0 if side == "BUY" else 105.0,
        "take_profit": 110.0 if side == "BUY" else 90.0,
        "rr": 2.0, "reasons": ["Bullish BOS", "Order block retest"],
        "factor_scores": {"structure_break": 15}, "candle_ts": candle_ts,
        "next_candle_at": candle_ts + 60_000,
    }


def test_signal_is_write_once_for_a_closed_candle() -> None:
    store = SignalStore(":memory:")
    try:
        original = store.record_signal("chart-a", _decision(), created_at=1)
        altered = store.record_signal("chart-a", {**_decision(), "side": "SELL", "score": 100}, created_at=2)
        assert altered == original
        assert store.latest_decision("chart-a")["side"] == "BUY"
        assert len(store.recent_signals("chart-a")) == 1
    finally:
        store.close()


def test_tp_sl_and_ambiguous_bar_outcomes_are_tracked_once() -> None:
    store = SignalStore(":memory:")
    try:
        signal = store.record_signal("chart-a", _decision(), created_at=1)
        tp = store.track_closed_candle("chart-a", {"t": signal["next_candle_at"], "o": 101, "h": 111, "l": 99, "c": 108})
        assert tp == [{"signal_id": signal["id"], "outcome": "TP", "result_r": 2.0, "outcome_at": signal["next_candle_at"]}]
        assert store.track_closed_candle("chart-a", {"t": signal["next_candle_at"] + 60_000, "o": 100, "h": 111, "l": 94, "c": 100}) == []

        second_ts = signal["next_candle_at"] + 120_000
        short = store.record_signal("chart-a", _decision("SELL", second_ts), created_at=2)
        ambiguous = store.track_closed_candle("chart-a", {"t": short["next_candle_at"], "o": 100, "h": 106, "l": 89, "c": 99})
        assert ambiguous[0]["outcome"] == "SL"
        assert ambiguous[0]["result_r"] == -1.0
    finally:
        store.close()


def test_wait_decisions_are_logged_without_trade_stats() -> None:
    store = SignalStore(":memory:")
    try:
        wait = store.record_signal("chart-a", _decision("WAIT"), created_at=1)
        assert wait["outcome"] == "NO_TRADE"
        assert store.stats("chart-a")["signal_count"] == 0
    finally:
        store.close()


def test_replaying_the_same_closed_bar_does_not_advance_expiry_twice() -> None:
    store = SignalStore(":memory:")
    try:
        signal = store.record_signal("chart-a", _decision(), created_at=1)
        bar = {"t": signal["next_candle_at"], "o": 100, "h": 102, "l": 99, "c": 101}
        assert store.track_closed_candle("chart-a", bar, expiry_candles=3) == []
        first_elapsed = store.decision_for_candle("chart-a", signal["candle_ts"])["candles_elapsed"]
        assert first_elapsed == 1
        assert store.track_closed_candle("chart-a", bar, expiry_candles=3) == []
        second_elapsed = store.decision_for_candle("chart-a", signal["candle_ts"])["candles_elapsed"]
        assert second_elapsed == 1
    finally:
        store.close()


def test_expiry_and_per_chart_stats_use_realized_outcomes() -> None:
    store = SignalStore(":memory:")
    try:
        buy = store.record_signal("chart-a", _decision(), created_at=1)
        for offset, price in enumerate((100, 101, 102), start=1):
            changed = store.track_closed_candle("chart-a", {
                "t": buy["next_candle_at"] + (offset - 1) * 60_000,
                "o": price, "h": price + 1, "l": price - 1, "c": price,
            }, expiry_candles=3)
        assert changed[0]["outcome"] == "EXPIRED"
        assert changed[0]["result_r"] == 0.4

        short = store.record_signal("chart-a", _decision("SELL", 1_700_000_180_000), created_at=2)
        store.track_closed_candle("chart-a", {"t": short["next_candle_at"], "o": 100, "h": 106, "l": 99, "c": 101})
        stats = store.stats("chart-a")
        assert stats["signal_count"] == 2
        assert stats["completed"] == 2
        assert stats["wins"] == 0
        assert stats["win_rate"] == 0
        assert abs(stats["avg_rr"] - (-0.3)) < 1e-12
    finally:
        store.close()

