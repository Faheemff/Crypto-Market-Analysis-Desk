"""Future rows cannot alter indexed decisions; replay writes CSV outputs."""
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from config import load_config
from core.models import Candle, ExchangeMarket, NoTrade
from backtest.backtester import Backtester, resample_candles
from backtest.metrics import calculate_metrics


def _candles(count: int) -> list[Candle]:
    result = []
    for index in range(count):
        price = Decimal("100") + Decimal(index % 5) / 10
        result.append(Candle(timestamp=index * 60_000, open=price, high=price + Decimal("1"), low=price - Decimal("1"), close=price, volume=Decimal("2")))
    return result


def test_future_candles_do_not_change_decision_at_fixed_step() -> None:
    config = load_config("config.yaml")
    market = ExchangeMarket(symbol="BTC/USDT:USDT", contract_size=Decimal("1"), amount_step=Decimal("0.001"), price_tick=Decimal("0.01"), min_amount=Decimal("0.001"), min_notional=Decimal("5"))
    backtester = Backtester(config, market)
    history = _candles(240)
    trend = resample_candles(history, 15 * 60_000)
    htf = resample_candles(history, 60 * 60_000)
    index = 220
    step_time = history[index].timestamp + 60_000
    trend_index = max(i for i, item in enumerate(trend) if item.timestamp + 15 * 60_000 <= step_time)
    htf_index = max(i for i, item in enumerate(htf) if item.timestamp + 60 * 60_000 <= step_time)
    prefix_result = backtester.decision_at("BTC/USDT:USDT", history, index, trend, trend_index, htf, htf_index, None, [], created_at=step_time)

    future = history + [
        Candle(timestamp=(240 + offset) * 60_000, open=Decimal("100"), high=Decimal("200"), low=Decimal("50"), close=Decimal("150"), volume=Decimal("100"))
        for offset in range(50)
    ]
    future_trend = resample_candles(future, 15 * 60_000)
    future_htf = resample_candles(future, 60 * 60_000)
    same_step = backtester.decision_at("BTC/USDT:USDT", future, index, future_trend, trend_index, future_htf, htf_index, None, [], created_at=step_time)
    assert prefix_result == same_step


@pytest.mark.asyncio
async def test_replay_produces_metrics_and_csv_artifacts() -> None:
    config = load_config("config.yaml")
    market = ExchangeMarket(symbol="BTC/USDT:USDT", contract_size=Decimal("1"), amount_step=Decimal("0.001"), price_tick=Decimal("0.01"), min_amount=Decimal("0.001"), min_notional=Decimal("5"))
    output_dir = Path(__file__).parent / f".backtest_{uuid4().hex}"
    try:
        result = await Backtester(config, market).run("BTC/USDT:USDT", _candles(120), output_dir=output_dir)
        assert result.metrics.trade_count == 0
        assert len(result.equity_curve) >= 120
        assert (output_dir / "BTC_USDT_USDT_trades.csv").exists()
        assert (output_dir / "BTC_USDT_USDT_equity.csv").exists()
        assert result.no_trade_reasons
    finally:
        if output_dir.exists():
            for file in output_dir.iterdir():
                file.unlink()
            output_dir.rmdir()


def test_metrics_use_net_trade_pnl_and_report_assumptions() -> None:
    metrics = calculate_metrics([], [(0, Decimal("1000")), (86_400_000, Decimal("1010"))], Decimal("1000"))
    assert metrics.total_return_pct == 1
    assert metrics.trade_count == 0 and metrics.sharpe_ratio is None
    assert "UTC daily returns" in metrics.sharpe_assumption
