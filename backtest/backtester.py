"""Historical replay through the live SMC engine, RiskManager, and PaperExecutor."""
from __future__ import annotations

import asyncio
import csv
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Callable

import pandas as pd

from config import AppConfig
from core.executor import PaperExecutor
from core.microstructure import order_book_metrics
from core.models import Candle, ExchangeMarket, NoTrade, OrderType, Position, Signal, Trade
from core.portfolio import Portfolio
from core.risk_manager import RiskContext, RiskManager, RiskRejection
from core.smc.engine import SMCEngine
from core.utils import utc_now_ms
from backtest.data_loader import DataLoader, DataGap
from backtest.metrics import Metrics, calculate_metrics


MicrostructureProvider = Callable[[int], tuple[dict[str, object] | None, list[dict[str, object]]]]


@dataclass(frozen=True)
class BacktestResult:
    """Replay artifacts, rejection counts, and summary metrics."""

    metrics: Metrics
    trades: tuple[Trade, ...]
    equity_curve: tuple[tuple[int, Decimal], ...]
    no_trade_reasons: dict[str, int]
    gaps: tuple[DataGap, ...]


@dataclass(frozen=True)
class WalkForwardResult:
    """Separate train/test results and a simple out-of-sample degradation warning."""

    train: BacktestResult
    test: BacktestResult
    overfit_warning: str | None


def resample_candles(candles: list[Candle], timeframe_ms: int) -> list[Candle]:
    """Aggregate closed candles by epoch-aligned OHLCV intervals with vectorized pandas."""
    if timeframe_ms < 1:
        raise ValueError("timeframe_ms must be positive")
    if not candles:
        return []
    frame = pd.DataFrame({
        "timestamp": [item.timestamp for item in candles],
        "open": [float(item.open) for item in candles],
        "high": [float(item.high) for item in candles],
        "low": [float(item.low) for item in candles],
        "close": [float(item.close) for item in candles],
        "volume": [float(item.volume) for item in candles],
    })
    frame["datetime"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
    frame = frame.set_index("datetime").sort_index()
    rule = pd.Timedelta(milliseconds=timeframe_ms)
    aggregated = frame.resample(rule, origin="epoch", label="left", closed="left").agg({
        "timestamp": "first", "open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum",
    }).dropna(subset=["open", "high", "low", "close"])
    result: list[Candle] = []
    for row in aggregated.itertuples():
        timestamp = int(pd.Timestamp(row.Index).timestamp() * 1000)
        result.append(Candle(timestamp=timestamp, open=Decimal(str(row.open)), high=Decimal(str(row.high)), low=Decimal(str(row.low)), close=Decimal(str(row.close)), volume=Decimal(str(row.volume))))
    return result


class Backtester:
    """Replay one closed candle at a time through shared strategy and risk services."""

    def __init__(self, config: AppConfig, market: ExchangeMarket, *, precision_exchange: object | None = None) -> None:
        self.config = config
        self.market = market
        self.precision_exchange = precision_exchange
        self.engine = SMCEngine(config)
        self.portfolio = Portfolio(Decimal(str(config.fees.taker_bps)), Decimal(str(config.fees.slippage_bps)), config.exchange.leverage_cap)

    def decision_at(
        self,
        symbol: str,
        entry_history: list[Candle],
        entry_index: int,
        trend_history: list[Candle],
        trend_index: int,
        htf_history: list[Candle],
        htf_index: int,
        order_book: dict[str, object] | None,
        trades: list[dict[str, object]],
        *,
        created_at: int,
    ) -> Signal | NoTrade:
        """Evaluate at an explicit index, slicing away all future candles first."""
        if min(entry_index, trend_index, htf_index) < 0:
            raise ValueError("decision indices must be non-negative")
        return self.engine.evaluate(
            symbol,
            entry_history[max(0, entry_index - self.config.candle_window + 1) : entry_index + 1],
            trend_history[max(0, trend_index - self.config.candle_window + 1) : trend_index + 1],
            htf_history[max(0, htf_index - self.config.candle_window + 1) : htf_index + 1],
            order_book,
            trades,
            created_at=created_at,
        )

    async def run(
        self,
        symbol: str,
        candles: list[Candle],
        *,
        microstructure_provider: MicrostructureProvider | None = None,
        output_dir: str | Path | None = None,
        starting_balance: Decimal | None = None,
    ) -> BacktestResult:
        """Replay data sequentially, filling prior limits before each new decision."""
        if not candles:
            raise ValueError("backtest requires at least one closed candle")
        ordered = sorted(candles, key=lambda item: item.timestamp)
        if any(item.timestamp == ordered[index - 1].timestamp for index, item in enumerate(ordered) if index):
            raise ValueError("backtest input contains duplicate candle timestamps")
        entry_ms = self._timeframe_ms(self.config.timeframes.entry)
        trend_ms = self._timeframe_ms(self.config.timeframes.trend)
        htf_ms = self._timeframe_ms(self.config.timeframes.htf)
        trend_history = resample_candles(ordered, trend_ms)
        htf_history = resample_candles(ordered, htf_ms)
        trend_closes = [item.timestamp + trend_ms for item in trend_history]
        htf_closes = [item.timestamp + htf_ms for item in htf_history]
        executor = PaperExecutor(self.config, starting_balance=starting_balance)
        risk = RiskManager(self.config)
        balance = starting_balance if starting_balance is not None else Decimal(str(self.config.paper.starting_balance_usdt))
        equity_curve: list[tuple[int, Decimal]] = []
        no_trade_reasons: Counter[str] = Counter()
        recorded_trades = 0
        limit_type = OrderType.LIMIT if self.config.smc.entry_type == "limit" else OrderType.MARKET

        for index, candle in enumerate(ordered):
            symbol_close = candle.close
            if candle.volume > 0:
                await executor.on_trade(symbol, candle.low, candle.volume, timestamp_ms=candle.timestamp + entry_ms)
                await executor.on_trade(symbol, candle.high, candle.volume, timestamp_ms=candle.timestamp + entry_ms)
            await executor.on_candle(symbol, candle.high, candle.low, candle.close, timestamp_ms=candle.timestamp + entry_ms)
            for trade in executor.trades[recorded_trades:]:
                await risk.record_trade_result(trade.pnl, timestamp_ms=trade.closed_at)
            recorded_trades = len(executor.trades)

            now = candle.timestamp + entry_ms
            balance = await executor.get_balance()
            positions = await executor.get_positions()
            snapshot = self.portfolio.snapshot(balance, positions, {symbol: symbol_close})
            await risk.update_unrealized(snapshot.unrealized_pnl, timestamp_ms=now, equity=snapshot.equity)
            equity_curve.append((now, snapshot.equity))

            closed_trend_count = bisect_right(trend_closes, now)
            closed_htf_count = bisect_right(htf_closes, now)
            if not closed_trend_count or not closed_htf_count:
                no_trade_reasons["higher_timeframe_not_ready"] += 1
                continue
            book, recent_trades = microstructure_provider(now) if microstructure_provider is not None else (None, [])
            decision = self.decision_at(
                symbol,
                ordered,
                index,
                trend_history,
                closed_trend_count - 1,
                htf_history,
                closed_htf_count - 1,
                book,
                recent_trades,
                created_at=now,
            )
            if isinstance(decision, NoTrade):
                for reason in decision.reasons:
                    no_trade_reasons[reason] += 1
                continue
            spread = order_book_metrics(book, self.config.microstructure.ob_depth_levels).spread_bps
            context = RiskContext(
                equity=snapshot.equity,
                market=self.market,
                open_positions=positions,
                now_ms=now,
                data_stale=False,
                exchange_connected=True,
                spread_bps=spread,
                exchange=self.precision_exchange,
                pending_order_symbols=tuple(order.symbol for order in executor.pending.values()),
            )
            approved = await risk.approve(decision, context, order_type=limit_type)
            if isinstance(approved, RiskRejection):
                for reason in approved.reasons:
                    no_trade_reasons[reason] += 1
                continue
            await executor.open_position(approved)

        for position in list(await executor.get_positions()):
            closed = await executor.close_position(position.id, "backtest_end")
            await risk.record_trade_result(closed.realized_pnl, timestamp_ms=closed.closed_at)
        for order in list(executor.pending):
            await executor.cancel_pending(order)
        if ordered:
            final_timestamp = ordered[-1].timestamp + entry_ms
            final_balance = await executor.get_balance()
            equity_curve.append((final_timestamp, final_balance))
        result_trades = tuple(executor.trades)
        start_cash = starting_balance if starting_balance is not None else Decimal(str(self.config.paper.starting_balance_usdt))
        summary = calculate_metrics(list(result_trades), equity_curve, start_cash)
        gaps = tuple(DataLoader.detect_gaps(ordered, self.config.timeframes.entry))
        result = BacktestResult(summary, result_trades, tuple(equity_curve), dict(no_trade_reasons), gaps)
        if output_dir is not None:
            self._write_outputs(Path(output_dir), symbol, result)
        return result

    async def walk_forward(
        self,
        symbol: str,
        candles: list[Candle],
        *,
        train_fraction: float = 0.7,
        warning_threshold_pct_points: float = 25.0,
        microstructure_provider: MicrostructureProvider | None = None,
        output_dir: str | Path | None = None,
    ) -> WalkForwardResult:
        """Replay chronological train/test splits with independent risk state."""
        if not 0.5 <= train_fraction < 1 or warning_threshold_pct_points < 0:
            raise ValueError("invalid walk-forward split or warning threshold")
        split = int(len(candles) * train_fraction)
        if split < 1 or split >= len(candles):
            raise ValueError("walk-forward requires non-empty train and test ranges")
        train = await self.run(symbol, candles[:split], microstructure_provider=microstructure_provider)
        test = await self.run(symbol, candles[split:], microstructure_provider=microstructure_provider)
        warning = None
        if train.metrics.total_return_pct - test.metrics.total_return_pct >= warning_threshold_pct_points:
            warning = "Test performance is materially below train performance; this can indicate overfitting."
        if output_dir is not None:
            base = Path(output_dir)
            self._write_outputs(base / "train", symbol, train)
            self._write_outputs(base / "test", symbol, test)
        return WalkForwardResult(train, test, warning)

    @staticmethod
    def _timeframe_ms(timeframe: str) -> int:
        """Map a configured CCXT timeframe to a fixed duration in milliseconds."""
        from core.data_feed import timeframe_milliseconds

        return timeframe_milliseconds(timeframe)

    @staticmethod
    def _write_outputs(directory: Path, symbol: str, result: BacktestResult) -> None:
        """Write completed trades and marked equity to CSV without plotting dependencies."""
        directory.mkdir(parents=True, exist_ok=True)
        safe_symbol = symbol.replace("/", "_").replace(":", "_")
        with (directory / f"{safe_symbol}_trades.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(("trade_id", "symbol", "side", "quantity", "entry", "exit", "pnl", "fees", "opened_at", "closed_at"))
            for trade in result.trades:
                writer.writerow((trade.trade_id, trade.symbol, trade.side.value, trade.quantity, trade.entry, trade.exit, trade.pnl, trade.fees, trade.opened_at, trade.closed_at))
        with (directory / f"{safe_symbol}_equity.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(("timestamp", "equity"))
            writer.writerows(result.equity_curve)
