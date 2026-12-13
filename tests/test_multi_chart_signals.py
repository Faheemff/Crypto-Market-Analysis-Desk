"""Signal risk ordering, explainability, timeframe alignment and fixed-bar evaluation."""
from __future__ import annotations

from multi_chart.data_feed import Candle
from multi_chart.signal_engine import evaluate_signal, market_trend, trade_plan
from multi_chart.service import ChartSession, live_preview


def _trend_candles(count: int, direction: int = 1, *, base_time: int = 1_700_000_000_000) -> list[Candle]:
    result = []
    for index in range(count):
        close = 100 + direction * index * 0.3
        result.append(Candle(base_time + index * 60_000, close - direction * 0.1, close + 1, close - 1, close, 100 + index % 7))
    return result


def test_market_trend_requires_closed_ema200_stack() -> None:
    assert market_trend(_trend_candles(220)) == "BULLISH"
    assert market_trend(_trend_candles(220, -1)) == "BEARISH"
    assert market_trend(_trend_candles(199)) == "RANGE"


def test_long_and_short_trade_plans_have_valid_price_order_and_rr() -> None:
    long = trade_plan("BUY", 100, 95, 110)
    short = trade_plan("SELL", 100, 105, 90)
    assert long is not None and long["rr"] == 2
    assert long["stop_loss"] < long["entry"] < long["take_profit"]
    assert short is not None and short["rr"] == 2
    assert short["take_profit"] < short["entry"] < short["stop_loss"]
    assert trade_plan("BUY", 100, 101, 110) is None
    assert trade_plan("SELL", 100, 99, 90) is None
    assert trade_plan("BUY", 100, 95, 108) is None


def test_signal_uses_last_closed_bar_and_waits_for_htf_agreement() -> None:
    entry = _trend_candles(220)
    higher = _trend_candles(220, -1, base_time=1_700_000_000_000)
    decision = evaluate_signal(entry, higher, timeframe="5m", symbol="BTC/USDT")
    assert decision["side"] == "WAIT"
    assert decision["entry"] is decision["stop_loss"] is decision["take_profit"] is None
    assert decision["candle_ts"] == entry[-1].t
    assert decision["next_candle_at"] == entry[-1].t + 300_000
    assert decision["trend"] == "BULLISH" and decision["higher_trend"] == "BEARISH"
    assert 0 <= decision["score"] <= 100
    assert 1 <= len(decision["reasons"]) <= 4


def test_fixed_closed_bar_decision_is_deterministic_when_future_arrives() -> None:
    history = _trend_candles(220)
    higher = _trend_candles(220)
    original = evaluate_signal(history, higher, timeframe="1m")
    later_history = history + _trend_candles(4, base_time=history[-1].t + 60_000)
    later_higher = higher + _trend_candles(4, base_time=higher[-1].t + 60_000)
    reevaluated_fixed_cutoff = evaluate_signal(history, higher, timeframe="1m")
    later_decision = evaluate_signal(later_history, later_higher, timeframe="1m")
    assert reevaluated_fixed_cutoff == original
    assert later_decision["candle_ts"] > original["candle_ts"]


def test_live_preview_rescores_forming_bar_without_recording_a_signal() -> None:
    anchor = 1_700_000_000_000 // 60_000 * 60_000
    closed = [Candle(anchor - (220 - index) * 60_000, 100 + index * .2, 102 + index * .2,
                     99 + index * .2, 101 + index * .2, 20 + index % 5) for index in range(220)]
    higher = [Candle(anchor - (220 - index) * 15 * 60_000, 100 + index * .2, 102 + index * .2,
                     99 + index * .2, 101 + index * .2, 200 + index % 5) for index in range(220)]
    forming = Candle(anchor, 144, 146, 143, 145, 35)
    chart = ChartSession("preview", "BTC/USDT", "1m", candles=closed, forming=forming,
                         connected=True, updated_at=anchor + 1_000, higher_timeframe="15m",
                         higher_candles=higher, higher_connected=True)
    preview = live_preview(chart, anchor + 1_000)
    assert preview["provisional"] is True
    assert preview["candle_ts"] == forming.t
    assert preview["as_of"] == anchor + 1_000
    assert chart.signal is None and chart.signal_log == []

    stale = live_preview(chart, anchor + 32_000)
    assert stale["side"] == "WAIT"
    assert "stale" in stale["reasons"][0].lower()
    assert chart.signal is None and chart.signal_log == []

