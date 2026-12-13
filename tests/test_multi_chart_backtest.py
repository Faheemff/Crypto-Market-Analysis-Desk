"""Fee/slippage and walk-forward simulation checks for the shared signal engine."""
from __future__ import annotations

from multi_chart import backtest as backtest_module
from multi_chart.backtest import net_trade_result, run_backtest
from multi_chart.data_feed import Candle


def test_net_trade_result_applies_adverse_slippage_and_two_fees() -> None:
    pnl, costs = net_trade_result("BUY", 100, 110, 95, 20, 0.1, 5)
    assert round(costs, 4) == round(20 * (100.05 + 109.945) * 0.001, 4)
    assert 193 < pnl < 194


def test_backtest_uses_next_bar_and_reports_cost_assumptions(monkeypatch) -> None:
    candles = [Candle(index * 60_000, 100, 101, 99, 100, 10) for index in range(201)]
    candles[200] = Candle(200 * 60_000, 100, 111, 99, 108, 10)

    def decision(history, _higher, *, timeframe, symbol):
        assert history[-1].t == 199 * 60_000
        return {"side": "BUY", "score": 80, "entry": 100.0, "stop_loss": 95.0, "take_profit": 110.0, "rr": 2.0}

    monkeypatch.setattr(backtest_module, "evaluate_signal", decision)
    result = run_backtest(candles, candles, timeframe="1m", fee_pct_per_side=0.1, slippage_bps_per_side=5)
    assert result["trades"] == 1
    assert result["results"][0]["outcome"] == "TP"
    assert result["fees_pct_per_side"] == 0.1
    assert result["slippage_bps_per_side"] == 5
    assert result["total_return_pct"] > 0


def test_backtest_skips_gap_when_next_bar_rr_falls_below_two(monkeypatch) -> None:
    candles = [Candle(index * 60_000, 100, 101, 99, 100, 10) for index in range(201)]
    candles[200] = Candle(200 * 60_000, 109, 111, 108, 110, 10)
    monkeypatch.setattr(backtest_module, "evaluate_signal", lambda *_args, **_kwargs: {
        "side": "BUY", "score": 80, "entry": 100.0, "stop_loss": 95.0, "take_profit": 110.0, "rr": 2.0,
    })
    result = run_backtest(candles, candles, timeframe="1m")
    assert result["trades"] == 0

