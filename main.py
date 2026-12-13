"""CLI lifecycle for PAPER, guarded LIVE, and OHLCV BACKTEST modes."""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import deque
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from math import isfinite
from pathlib import Path
from typing import Callable
from uuid import uuid4

from loguru import logger

from backtest.backtester import Backtester
from backtest.data_loader import DataLoader
from config import AppConfig, Secrets, load_config, load_secrets
from core.ai_filter import AIFilter
from core.data_feed import DataFeed, MarketEvent, _market_metadata, create_mexc_pro, timeframe_milliseconds
from core.display import Dashboard, DisplayState
from core.executor import Executor, LiveExecutor, PaperExecutor
from core.indicators import atr, bollinger, ema, macd, rsi, vwap
from core.microstructure import combine_metrics, order_book_metrics
from core.models import NoTrade, OrderType, Side, Signal
from core.news import NewsFeed
from core.portfolio import Portfolio
from core.risk_manager import RiskContext, RiskManager, RiskRejection
from core.smc.engine import SMCEngine
from core.smc.fvg import find_fvgs
from core.smc.liquidity import detect_sweeps, find_liquidity_pools
from core.smc.order_blocks import find_order_blocks
from core.smc.structure import analyze_structure
from core.smc.zones import range_position
from core.storage import Database
from core.utils import utc_now_ms
from core.web_dashboard import WebDashboard
from vercel_app import app


def validate_live_safeguards(
    mode: str,
    config: AppConfig,
    secrets: Secrets,
    *,
    confirm_reader: Callable[[str], str] = input,
    is_interactive: bool | None = None,
) -> None:
    """Require CLI live mode, config opt-in, both MEXC keys, and typed confirmation."""
    if mode != "live":
        return
    missing: list[str] = []
    if config.mode_defaults.live_confirmed is not True:
        missing.append("mode_defaults.live_confirmed must be true")
    if not secrets.mexc_api_key or not secrets.mexc_api_secret:
        missing.append("MEXC_API_KEY and MEXC_API_SECRET are required")
    interactive = sys.stdin.isatty() if is_interactive is None else is_interactive
    if not interactive:
        missing.append("live mode requires an interactive terminal")
    if missing:
        raise ValueError("live mode refused: " + "; ".join(missing))
    try:
        confirmation = confirm_reader('Type exactly "I UNDERSTAND THE RISK" to continue: ')
    except (EOFError, OSError) as exc:
        raise ValueError("live mode refused: interactive confirmation was unavailable") from exc
    if confirmation != "I UNDERSTAND THE RISK":
        raise ValueError("live mode refused: typed confirmation did not match")


def parse_utc_date_range(start_date: str, end_date: str) -> tuple[int, int]:
    """Parse inclusive YYYY-MM-DD dates as a UTC half-open epoch-millisecond range."""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", start_date) is None or re.fullmatch(r"\d{4}-\d{2}-\d{2}", end_date) is None:
        raise ValueError("backtest dates must use YYYY-MM-DD")
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except ValueError as exc:
        raise ValueError("backtest dates must use YYYY-MM-DD") from exc
    if end < start:
        raise ValueError("--to must be on or after --from")
    start_dt = datetime.combine(start, time.min, tzinfo=timezone.utc)
    end_dt = datetime.combine(end + timedelta(days=1), time.min, tzinfo=timezone.utc)
    return int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


def redact_secrets(message: str, secrets: Secrets | None) -> str:
    """Remove configured credential values from command-line error text."""
    if secrets is None:
        return message
    for value in (secrets.mexc_api_key, secrets.mexc_api_secret, secrets.anthropic_api_key):
        if value:
            message = message.replace(value, "[REDACTED]")
    return message


async def _run_backtest(config: AppConfig, secrets: Secrets, symbol: str, start_date: str, end_date: str) -> None:
    """Download/cache candles, run the shared replay, walk forward, and print metrics."""
    start_ms, end_ms = parse_utc_date_range(start_date, end_date)
    exchange = create_mexc_pro(config, secrets)
    try:
        loader = DataLoader(exchange, Path("data"))
        candles = await loader.download_ohlcv(symbol, config.timeframes.entry, start_ms, end_ms)
        if not candles:
            raise RuntimeError("backtest returned no closed OHLCV candles")
        market = _market_metadata(exchange, symbol)
        backtester = Backtester(config, market, precision_exchange=exchange)
        gaps = loader.detect_gaps(candles, config.timeframes.entry)
        print(f"Loaded {len(candles)} closed candles for {symbol}; gaps={len(gaps)}")
        if gaps:
            print(f"First data gap: {gaps[0].missing_candles} candle(s) between {gaps[0].previous_timestamp} and {gaps[0].next_timestamp}")
        result = await backtester.run(symbol, candles, output_dir=Path("data") / "backtests")
        walk = await backtester.walk_forward(symbol, candles, output_dir=Path("data") / "walk_forward")
        _print_metrics("FULL", result.metrics)
        _print_metrics("TRAIN", walk.train.metrics)
        _print_metrics("TEST", walk.test.metrics)
        if walk.overfit_warning:
            print(f"WARNING: {walk.overfit_warning}")
        if result.metrics.trade_count == 0:
            print("No trades were taken. The rule engine rejects setups when historical order-book/CVD data is unavailable.")
        print(f"Rejected decisions by reason: {result.no_trade_reasons}")
        print("CSV output: data/backtests and data/walk_forward")
    finally:
        await exchange.close()


def _print_metrics(label: str, metrics) -> None:
    """Print the metric fields without implying predictive performance."""
    print(
        f"{label}: trades={metrics.trade_count} return={metrics.total_return_pct:.3f}% "
        f"win_rate={metrics.win_rate_pct:.2f}% avg_win={metrics.average_win:.6f} "
        f"avg_loss={metrics.average_loss:.6f} profit_factor={metrics.profit_factor} "
        f"expectancy={metrics.expectancy:.6f} max_drawdown={metrics.max_drawdown_pct:.3f}% "
        f"sharpe={metrics.sharpe_ratio} trades_per_day={metrics.trades_per_day:.3f} "
        f"longest_loss_streak={metrics.longest_losing_streak}"
    )
    print(f"  Sharpe assumption: {metrics.sharpe_assumption}")


async def _run_trading(config: AppConfig, secrets: Secrets, mode: str, *, no_dashboard: bool = False, dashboard_mode: str = "web") -> None:
    """Start market streams, strategy/risk, executor monitor, dashboard, and shutdown tasks."""
    if dashboard_mode not in ("web", "terminal"):
        raise ValueError("dashboard_mode must be 'web' or 'terminal'")
    database = Database(config.database_url)
    database.initialize()
    exchange = create_mexc_pro(config, secrets, authenticated=mode == "live")
    feed = DataFeed(exchange, config)
    ai_filter = AIFilter(config.ai, api_key=secrets.anthropic_api_key)
    risk = RiskManager(config, database, kill_switch_path=Path("STOP"))
    executor: Executor
    if mode == "live":
        live_executor = LiveExecutor(exchange, config, risk, dry_check=False, database=database)
        executor = live_executor
    else:
        paper_executor = PaperExecutor(config, database=database)
        executor = paper_executor
    portfolio = Portfolio(Decimal(str(config.fees.taker_bps)), Decimal(str(config.fees.slippage_bps)), config.exchange.leverage_cap)
    engine = SMCEngine(config)
    stop = asyncio.Event()
    display_queue: asyncio.Queue[DisplayState] = asyncio.Queue(maxsize=1)
    web_dashboard = WebDashboard(config.dashboard.web_port) if not no_dashboard and dashboard_mode == "web" else None
    news_feed = NewsFeed(config.dashboard.news_feeds, refresh_sec=config.dashboard.news_refresh_sec) if web_dashboard is not None else None
    latest_signals: dict[str, Signal | NoTrade | None] = {symbol: None for symbol in config.exchange.symbols}
    chart_analysis_cache: dict[tuple[str, str], tuple[tuple[int | None, int], dict, dict]] = {}
    recent_logs: deque[str] = deque(maxlen=10)
    sink_id = logger.add(lambda message: recent_logs.append(str(message).rstrip()), level="INFO")
    service_tasks: list[asyncio.Task] = []

    async def publish_display() -> None:
        """Publish a coalesced immutable display snapshot at the dashboard rate."""
        positions = await executor.get_positions()
        web_symbols: list[dict] = []
        for symbol in config.exchange.symbols:
            snapshot = feed.snapshot(symbol)
            micro = combine_metrics(snapshot.order_book, snapshot.trades, depth_levels=config.microstructure.ob_depth_levels, cvd_window_sec=config.microstructure.cvd_window_sec)
            marked_positions = tuple((position, feed.snapshot(position.symbol).last_price) for position in positions)
            risk_state = risk.state
            today_pnl = risk_state.realized_pnl + risk_state.unrealized_pnl if risk_state else Decimal("0")
            loss_pct = Decimal("0")
            if risk_state and risk_state.start_equity > 0:
                loss_pct = max(Decimal("0"), -(risk_state.realized_pnl + risk_state.unrealized_pnl) / risk_state.start_equity * Decimal("100"))
            display_state = DisplayState(
                symbol=symbol,
                mode=mode,
                price=snapshot.last_price,
                spread_bps=micro.spread_bps,
                obi=micro.obi,
                cvd_slope=micro.cvd_slope,
                signal=latest_signals[symbol],
                positions=marked_positions,
                today_pnl=today_pnl,
                daily_loss_used_pct=loss_pct,
                loss_streak=risk_state.consecutive_losses if risk_state else 0,
                cooldown_until_ms=risk_state.cooldown_until if risk_state else 0,
                updated_at_ms=snapshot.updated_at or utc_now_ms(),
                stale=snapshot.stale,
                recent_logs=tuple(recent_logs),
            )
            if not no_dashboard and dashboard_mode == "terminal":
                if display_queue.full():
                    display_queue.get_nowait()
                display_queue.put_nowait(display_state)
            if web_dashboard is not None:
                web_symbols.append(_web_market_payload(display_state, feed, config, analysis_cache=chart_analysis_cache))
        if web_dashboard is not None:
            await web_dashboard.publish({"symbols": web_symbols, "news": [item.as_dict() for item in news_feed.items], "news_updated_at": news_feed.updated_at, "updated_at": utc_now_ms()})

    async def persist_decision(symbol: str, decision: Signal | NoTrade, status: str) -> None:
        """Store accepted and rejected decisions with all visible reasons."""
        decision_id = uuid4().hex
        if isinstance(decision, Signal):
            payload = decision.model_dump(mode="json")
            side, score = decision.side.value, decision.score
        else:
            payload = decision.model_dump(mode="json")
            side, score = None, None
        await database.persist_signal(decision_id, symbol, status, side, score, payload, decision.created_at)

    async def monitor_loop() -> None:
        """Drain market events, simulate paper fills, and refresh risk marks periodically."""
        if mode == "paper":
            assert isinstance(executor, PaperExecutor)
        recorded = len(executor.trades)
        next_reconcile = asyncio.get_running_loop().time() + config.reconcile_minutes * 60
        next_risk_update = asyncio.get_running_loop().time()
        while not stop.is_set():
            try:
                event = await asyncio.wait_for(feed.monitor_events.get(), timeout=1.0)
            except asyncio.TimeoutError:
                event = None
            if mode == "paper" and event is not None and event.kind == "trades":
                for trade in event.payload:
                    price, amount = trade.get("price"), trade.get("amount")
                    if price is not None and amount is not None:
                        await executor.on_trade(event.symbol, Decimal(str(price)), Decimal(str(amount)), timestamp_ms=int(trade.get("timestamp") or event.timestamp))
            elif mode == "paper" and event is not None and event.kind == "order_book":
                bids = event.payload.get("bids") or []
                asks = event.payload.get("asks") or []
                if bids and asks:
                    last = feed.snapshot(event.symbol).last_price
                    if last is not None:
                        await executor.on_price_tick(event.symbol, Decimal(str(bids[0][0])), Decimal(str(asks[0][0])), last, timestamp_ms=event.timestamp)
            elif mode == "paper" and event is not None and event.kind == "candle" and event.timeframe == config.timeframes.entry:
                candle = event.payload
                await executor.on_candle(event.symbol, candle.high, candle.low, candle.close, timestamp_ms=candle.timestamp + feed.timeframe_ms)
            if mode == "paper":
                for trade in executor.trades[recorded:]:
                    await risk.record_trade_result(trade.pnl, timestamp_ms=trade.closed_at)
                    logger.info("Paper trade completed {} pnl={}", trade.trade_id, trade.pnl)
                recorded = len(executor.trades)
            elif asyncio.get_running_loop().time() >= next_reconcile:
                assert isinstance(executor, LiveExecutor)
                await executor.reconcile()
                next_reconcile = asyncio.get_running_loop().time() + config.reconcile_minutes * 60
            if asyncio.get_running_loop().time() >= next_risk_update:
                positions = await executor.get_positions()
                balance = await executor.get_balance()
                marks = {position.symbol: feed.snapshot(position.symbol).last_price for position in positions}
                marked = portfolio.snapshot(balance, positions, {key: value for key, value in marks.items() if value is not None})
                await risk.update_unrealized(marked.unrealized_pnl, timestamp_ms=utc_now_ms(), equity=marked.equity)
                next_risk_update = asyncio.get_running_loop().time() + 5.0

    async def strategy_loop() -> None:
        """Evaluate the engine only on closed entry-timeframe candle events."""
        while not stop.is_set():
            event = await feed.events.get()
            if event.kind != "candle" or event.timeframe != config.timeframes.entry:
                continue
            symbol = event.symbol
            candle = event.payload
            entry_candles = feed.get_candles(symbol, config.timeframes.entry)
            if not entry_candles or entry_candles[-1].timestamp != candle.timestamp:
                continue
            decision_at = candle.timestamp + feed.timeframe_ms
            snapshot = feed.snapshot(symbol)
            if snapshot.stale:
                decision: Signal | NoTrade = NoTrade(symbol=symbol, reasons=["stale_data"], created_at=decision_at)
                latest_signals[symbol] = decision
                await persist_decision(symbol, decision, "REJECTED")
                await publish_display()
                continue
            decision = engine.evaluate(
                symbol,
                entry_candles,
                feed.get_candles(symbol, config.timeframes.trend),
                feed.get_candles(symbol, config.timeframes.htf),
                snapshot.order_book,
                snapshot.trades,
                created_at=decision_at,
            )
            if isinstance(decision, NoTrade):
                latest_signals[symbol] = decision
                await persist_decision(symbol, decision, "REJECTED")
                logger.info("No trade for {}: {}", symbol, "; ".join(decision.reasons))
                await publish_display()
                continue
            micro = combine_metrics(snapshot.order_book, snapshot.trades, depth_levels=config.microstructure.ob_depth_levels, cvd_window_sec=config.microstructure.cvd_window_sec, now_ms=decision_at)
            if config.ai.enabled:
                ai_result = await ai_filter.filter_signal(decision, _ai_snapshot(decision, snapshot, micro, feed, config))
                if not ai_result.allowed:
                    decision = NoTrade(symbol=symbol, reasons=[ai_result.reason], created_at=decision_at)
                    latest_signals[symbol] = decision
                    await persist_decision(symbol, decision, "AI_REJECTED")
                    await publish_display()
                    continue
            latest_signals[symbol] = decision
            await persist_decision(symbol, decision, "RULE_SIGNAL")
            positions = await executor.get_positions()
            balance = await executor.get_balance()
            marks = {position.symbol: feed.snapshot(position.symbol).last_price for position in positions}
            snapshot_equity = portfolio.snapshot(balance, positions, {key: value for key, value in marks.items() if value is not None})
            await risk.update_unrealized(snapshot_equity.unrealized_pnl, timestamp_ms=decision_at, equity=snapshot_equity.equity)
            context = RiskContext(
                equity=snapshot_equity.equity,
                market=feed.market_metadata[symbol],
                open_positions=positions,
                now_ms=decision_at,
                data_stale=snapshot.stale,
                exchange_connected=not snapshot.stale,
                spread_bps=micro.spread_bps,
                exchange=exchange,
                pending_order_symbols=tuple(order.symbol for order in executor.pending.values()) if isinstance(executor, PaperExecutor) else (),
            )
            order_type = OrderType.LIMIT if config.smc.entry_type == "limit" else OrderType.MARKET
            approved = await risk.approve(decision, context, order_type=order_type)
            if isinstance(approved, RiskRejection):
                rejected = NoTrade(symbol=symbol, reasons=list(approved.reasons), created_at=decision_at)
                latest_signals[symbol] = rejected
                await persist_decision(symbol, rejected, "RISK_REJECTED")
                logger.warning("Risk rejected {}: {}", symbol, "; ".join(approved.reasons))
                await publish_display()
                continue
            await database.persist_order(approved.client_order_id, symbol, "APPROVED", approved.model_dump(mode="json"), approved.approved_at)
            position = await executor.open_position(approved)
            status = "OPEN" if position is not None else "PENDING"
            await database.persist_order(approved.client_order_id, symbol, status, approved.model_dump(mode="json"), approved.approved_at)
            logger.info("{} {} order {}", mode.upper(), decision.side.value, status.lower())
            await publish_display()

    async def stale_and_stop_watcher() -> None:
        """Trigger orderly shutdown as soon as the STOP kill-switch file appears."""
        marker = Path("STOP")
        while not stop.is_set():
            if marker.exists():
                logger.critical("STOP kill switch detected; stopping entries and closing positions")
                stop.set()
                return
            await asyncio.sleep(0.5)

    async def display_publisher() -> None:
        """Refresh stale-data and risk timer presentation twice per second."""
        while not stop.is_set():
            await publish_display()
            await asyncio.sleep(0.5)

    try:
        await feed.warmup()
        if mode == "paper":
            assert isinstance(executor, PaperExecutor)
            for symbol in config.exchange.symbols:
                candles = feed.get_candles(symbol, config.timeframes.entry)
                if candles:
                    executor.last_prices[symbol] = candles[-1].close
        if mode == "live":
            assert isinstance(executor, LiveExecutor)
            await executor.initialize()
        if web_dashboard is not None and not stop.is_set():
            dashboard_url = await web_dashboard.start()
            logger.info("Local browser dashboard: {}", dashboard_url)
        if Path("STOP").exists():
            logger.critical("STOP already exists at startup; refusing new entries")
            stop.set()
    except Exception as exc:
        if web_dashboard is not None:
            await web_dashboard.stop()
        await exchange.close()
        database.close()
        logger.remove(sink_id)
        raise RuntimeError(f"startup failed ({type(exc).__name__}); no trading started") from exc

    service_tasks.append(asyncio.create_task(strategy_loop(), name="strategy_loop"))
    service_tasks.append(asyncio.create_task(monitor_loop(), name="executor_monitor"))
    service_tasks.append(asyncio.create_task(stale_and_stop_watcher(), name="stop_watcher"))
    service_tasks.append(asyncio.create_task(display_publisher(), name="display_publisher"))
    service_tasks.append(asyncio.create_task(feed.run(warmup=False), name="data_feed"))
    if web_dashboard is not None and news_feed is not None and not stop.is_set():
        service_tasks.append(asyncio.create_task(news_feed.run(stop), name="news_feed"))
    if not no_dashboard and dashboard_mode == "terminal" and not stop.is_set():
        service_tasks.append(asyncio.create_task(Dashboard().run(display_queue, stop), name="dashboard"))
    stop_waiter = asyncio.create_task(stop.wait(), name="stop_waiter")
    try:
        while not stop.is_set():
            done, _ = await asyncio.wait([stop_waiter, *service_tasks], timeout=0.5, return_when=asyncio.FIRST_COMPLETED)
            if stop_waiter in done:
                break
            for task in done:
                if task is stop_waiter:
                    continue
                exception = task.exception()
                if exception is not None:
                    logger.error("Service task {} failed ({})", task.get_name(), type(exception).__name__)
                    raise exception
                if not stop.is_set():
                    raise RuntimeError(f"service task {task.get_name()} exited unexpectedly")
    finally:
        stop.set()
        await feed.stop()
        for task in [*service_tasks, stop_waiter]:
            if not task.done():
                task.cancel()
        await asyncio.gather(*service_tasks, stop_waiter, return_exceptions=True)
        try:
            await executor.close_all_positions("shutdown")
        except Exception as exc:
            logger.critical("Position shutdown protection failed ({})", type(exc).__name__)
        if web_dashboard is not None:
            await web_dashboard.stop()
        await ai_filter.close()
        await exchange.close()
        database.close()
        logger.remove(sink_id)


def _ai_snapshot(signal: Signal, snapshot, micro, feed: DataFeed, config: AppConfig) -> dict:
    """Build a compact indicators, microstructure, SMC, and last-30-candle snapshot."""
    candles = feed.get_candles(signal.symbol, config.timeframes.entry)
    highs = [float(item.high) for item in candles]
    lows = [float(item.low) for item in candles]
    closes = [float(item.close) for item in candles]
    indicators = {
        "rsi": rsi(closes, config.indicators.rsi)[-1] if len(closes) else None,
        "ema_fast": ema(closes, config.indicators.ema_fast)[-1] if len(closes) else None,
        "ema_slow": ema(closes, config.indicators.ema_slow)[-1] if len(closes) else None,
        "atr": atr(highs, lows, closes, config.indicators.atr)[-1] if len(closes) else None,
        "macd": macd(closes, *config.indicators.macd)[0][-1] if len(closes) else None,
    }
    structure = analyze_structure(candles, config.smc.swing_lookback)
    levels = {
        "trend": structure.trend.value,
        "swing_high": structure.latest_high.price if structure.latest_high else None,
        "swing_low": structure.latest_low.price if structure.latest_low else None,
    }
    return {
        "indicators": indicators,
        "microstructure": {"obi": micro.obi, "cvd_slope": micro.cvd_slope, "spread_bps": micro.spread_bps},
        "smc_levels": levels,
        "last30_candles": [[item.timestamp, str(item.open), str(item.high), str(item.low), str(item.close), str(item.volume)] for item in candles[-30:]],
    }


def _web_market_payload(state: DisplayState, feed: DataFeed, config: AppConfig, *, analysis_cache: dict | None = None) -> dict:
    """Serialize one market, signal, position, and closed-candle snapshot for the UI."""
    signal_payload: dict | None = None
    if isinstance(state.signal, Signal):
        signal_payload = {
            "type": "signal",
            "side": state.signal.side.value,
            "score": state.signal.score,
            "entry": str(state.signal.entry),
            "stop_loss": str(state.signal.stop_loss),
            "take_profit": str(state.signal.take_profit),
            "rr": str(state.signal.rr),
            "reasons": list(state.signal.reasons),
            "created_at": state.signal.created_at,
        }
    elif isinstance(state.signal, NoTrade):
        signal_payload = {"type": "no_trade", "reasons": list(state.signal.reasons), "created_at": state.signal.created_at}
    full_chart_history = {timeframe: feed.get_candles(state.symbol, timeframe) for timeframe in feed.timeframes}
    chart_history = {timeframe: history[-160:] for timeframe, history in full_chart_history.items()}
    candles = {
        timeframe: [
            {"t": item.timestamp, "o": float(item.open), "h": float(item.high), "l": float(item.low), "c": float(item.close), "v": float(item.volume)}
            for item in history
        ]
        for timeframe, history in chart_history.items()
    }
    current_ms = utc_now_ms()
    live_bars = getattr(feed, "forming_candles", {})
    forming_candles = {}
    for timeframe in feed.timeframes:
        live_bar = live_bars.get((state.symbol, timeframe))
        frame_ms = timeframe_milliseconds(timeframe)
        if live_bar is not None and live_bar["t"] <= current_ms < live_bar["t"] + frame_ms:
            forming_candles[timeframe] = {
                key: live_bar[key] for key in ("t", "o", "h", "l", "c", "v", "live", "updated_at")
            }
    entry_history = feed.get_candles(state.symbol, config.timeframes.entry)
    closes = [float(item.close) for item in entry_history]
    highs = [float(item.high) for item in entry_history]
    lows = [float(item.low) for item in entry_history]

    def last_value(values) -> str | None:
        """Encode one finite indicator value as a JSON-safe decimal string."""
        if not len(values) or not isfinite(float(values[-1])):
            return None
        return str(float(values[-1]))

    macd_line, macd_signal, _ = macd(closes, *config.indicators.macd)
    indicator_payload = {
        "rsi": last_value(rsi(closes, config.indicators.rsi)),
        "ema_fast": last_value(ema(closes, config.indicators.ema_fast)),
        "ema_slow": last_value(ema(closes, config.indicators.ema_slow)),
        "atr": last_value(atr(highs, lows, closes, config.indicators.atr)),
        "macd": last_value(macd_line),
        "macd_signal": last_value(macd_signal),
    }
    chart_layers: dict[str, dict] = {}
    timeframe_analysis: dict[str, dict] = {}
    for timeframe in feed.timeframes:
        history = chart_history[timeframe]
        cache_key = (state.symbol, timeframe)
        cache_token = (history[-1].timestamp if history else None, len(history))
        cached = analysis_cache.get(cache_key) if analysis_cache is not None else None
        if cached is not None and cached[0] == cache_token:
            timeframe_analysis[timeframe], chart_layers[timeframe] = cached[1], cached[2]
            continue
        tf_closes = [float(item.close) for item in history]
        tf_highs = [float(item.high) for item in history]
        tf_lows = [float(item.low) for item in history]
        tf_volumes = [float(item.volume) for item in history]
        tf_timestamps = [item.timestamp for item in history]
        full_history = full_chart_history[timeframe]
        full_closes = [float(item.close) for item in full_history]
        full_highs = [float(item.high) for item in full_history]
        full_lows = [float(item.low) for item in full_history]
        full_volumes = [float(item.volume) for item in full_history]
        full_timestamps = [item.timestamp for item in full_history]
        tf_structure = analyze_structure(history, config.smc.swing_lookback)
        tf_atr = atr(tf_highs, tf_lows, tf_closes, config.indicators.atr)
        chart_length = len(history)
        fast_series = ema(full_closes, config.indicators.ema_fast)[-chart_length:] if chart_length else []
        slow_series = ema(full_closes, config.indicators.ema_slow)[-chart_length:] if chart_length else []
        trend_series = ema(full_closes, config.indicators.ema_trend)[-chart_length:] if chart_length else []
        _, bb_upper_full, bb_lower_full = bollinger(full_closes, *config.indicators.bb)
        bb_upper, bb_lower = bb_upper_full[-chart_length:] if chart_length else [], bb_lower_full[-chart_length:] if chart_length else []
        vwap_full = vwap(full_highs, full_lows, full_closes, full_volumes, full_timestamps)
        vwap_series = vwap_full[-chart_length:] if chart_length else []
        session_pv = session_volume = 0.0
        if full_timestamps:
            current_utc_day = full_timestamps[-1] // 86_400_000
            for high_value, low_value, close_value, volume_value, timestamp_value in zip(full_highs, full_lows, full_closes, full_volumes, full_timestamps, strict=True):
                if timestamp_value // 86_400_000 == current_utc_day:
                    session_pv += ((high_value + low_value + close_value) / 3.0) * volume_value
                    session_volume += volume_value

        def finite_series(values) -> list[float | None]:
            """Keep chart arrays aligned while converting warm-up NaNs to JSON nulls."""
            return [float(value) if isfinite(float(value)) else None for value in values]

        blocks = find_order_blocks(
            history, tf_structure.breaks, tf_atr.tolist(),
            max_age_candles=config.smc.ob_max_age_candles,
            displacement_atr=config.smc.displacement_atr,
        )
        fvgs = find_fvgs(history, tf_atr.tolist(), min_size_atr=config.smc.fvg_min_size_atr)
        pools = find_liquidity_pools(tf_structure.swings, tf_atr.tolist(), swing_lookback=config.smc.swing_lookback)
        sweeps = detect_sweeps(history, pools)
        dealing_range = range_position(tf_closes[-1], tf_structure) if tf_closes else None
        chart_layers[timeframe] = {
            "ema_fast": finite_series(fast_series),
            "ema_slow": finite_series(slow_series),
            "ema_trend": finite_series(trend_series),
            "vwap": finite_series(vwap_series),
            "vwap_state": {"pv": session_pv, "volume": session_volume},
            "bb_upper": finite_series(bb_upper),
            "bb_lower": finite_series(bb_lower),
            "swings": [
                {"index": point.index, "price": point.price, "kind": point.kind}
                for point in tf_structure.swings[-24:]
            ],
            "breaks": [
                {"index": item.index, "level": item.level, "side": item.side.value, "kind": item.kind.value}
                for item in tf_structure.breaks[-8:]
            ],
            "order_blocks": [
                {"start": item.source_index, "low": item.low, "high": item.high, "side": item.side.value, "status": item.status.value}
                for item in blocks[-8:] if item.tradable
            ],
            "fvgs": [
                {"start": item.created_index, "low": item.low, "high": item.high, "side": item.side.value, "fill_pct": item.fill_pct}
                for item in fvgs[-12:] if item.tradable
            ],
            "liquidity": [
                {"level": item.level, "tolerance": item.tolerance, "kind": item.kind, "confirmed_at": item.confirmed_at}
                for item in pools[-10:]
            ],
            "sweeps": [
                {"index": item.index, "level": item.pool.level, "side": item.side.value}
                for item in sweeps[-8:]
            ],
            "range": None if dealing_range is None else {
                "low": dealing_range.low,
                "high": dealing_range.high,
                "equilibrium": dealing_range.equilibrium,
                "fib": [
                    {"ratio": ratio, "price": dealing_range.low + (dealing_range.high - dealing_range.low) * ratio}
                    for ratio in (0.236, 0.382, 0.5, 0.618, 0.786)
                ],
            },
        }
        fast_value = last_value(fast_series)
        slow_value = last_value(slow_series)
        close_value = tf_closes[-1] if tf_closes else None
        ema_bias = "unavailable"
        if close_value is not None and fast_value is not None and slow_value is not None:
            fast_float, slow_float = float(fast_value), float(slow_value)
            if close_value > fast_float > slow_float:
                ema_bias = "bullish"
            elif close_value < fast_float < slow_float:
                ema_bias = "bearish"
            else:
                ema_bias = "mixed"
        timeframe_analysis[timeframe] = {
            "trend": tf_structure.trend.value,
            "ema_bias": ema_bias,
            "ema_fast": fast_value,
            "ema_slow": slow_value,
            "last_close": str(close_value) if close_value is not None else None,
            "swing_high": str(tf_structure.latest_high.price) if tf_structure.latest_high else None,
            "swing_low": str(tf_structure.latest_low.price) if tf_structure.latest_low else None,
        }
        if analysis_cache is not None:
            analysis_cache[cache_key] = (cache_token, timeframe_analysis[timeframe], chart_layers[timeframe])
    structure = analyze_structure(entry_history, config.smc.swing_lookback)
    positions = []
    for position, mark in state.positions:
        pnl = None
        if mark is not None:
            pnl = (mark - position.entry) * position.quantity if position.side == Side.LONG else (position.entry - mark) * position.quantity
        positions.append({
            "symbol": position.symbol,
            "side": position.side.value,
            "quantity": str(position.quantity),
            "entry": str(position.entry),
            "stop_loss": str(position.stop_loss),
            "take_profit": str(position.take_profit),
            "unrealized": str(pnl) if pnl is not None else None,
        })
    return {
        "symbol": state.symbol,
        "data_source": config.exchange.name.upper(),
        "ai_confirmation_enabled": config.ai.enabled,
        "mode": state.mode,
        "price": str(state.price) if state.price is not None else None,
        "spread_bps": str(state.spread_bps) if state.spread_bps is not None else None,
        "obi": str(state.obi) if state.obi is not None else None,
        "cvd_slope": str(state.cvd_slope) if state.cvd_slope is not None else None,
        "today_pnl": str(state.today_pnl),
        "daily_loss_used_pct": str(state.daily_loss_used_pct),
        "loss_streak": state.loss_streak,
        "cooldown_until_ms": state.cooldown_until_ms,
        "updated_at": state.updated_at_ms,
        "stale": state.stale,
        "signal": signal_payload,
        "positions": positions,
        "candles": candles,
        "forming_candles": forming_candles,
        "chart_layers": chart_layers,
        "indicators": indicator_payload,
        "indicator_periods": {"ema_fast": config.indicators.ema_fast, "ema_slow": config.indicators.ema_slow, "ema_trend": config.indicators.ema_trend, "bb_period": config.indicators.bb[0], "bb_deviations": config.indicators.bb[1]},
        "timeframe_analysis": timeframe_analysis,
        "strategy_timeframes": config.timeframes.model_dump(),
        "structure": {
            "trend": structure.trend.value,
            "swing_high": str(structure.latest_high.price) if structure.latest_high else None,
            "swing_low": str(structure.latest_low.price) if structure.latest_low else None,
        },
    }
def build_parser() -> argparse.ArgumentParser:
    """Create the documented paper/live/backtest command-line parser."""
    parser = argparse.ArgumentParser(description="Experimental MEXC USDT perpetual SMC scalper")
    parser.add_argument("--mode", choices=("paper", "live", "backtest"), default=None)
    parser.add_argument("--symbol", default=None)
    parser.add_argument("--from", dest="from_date", default=None, help="UTC date YYYY-MM-DD for backtest")
    parser.add_argument("--to", dest="to_date", default=None, help="inclusive UTC date YYYY-MM-DD for backtest")
    parser.add_argument("--dashboard", choices=("web", "terminal"), default="web", help="local browser UI or Rich terminal UI")
    parser.add_argument("--no-dashboard", action="store_true")
    parser.add_argument("--config", default=str(Path(__file__).with_name("config.yaml")))
    return parser


def main(argv: list[str] | None = None) -> int:
    """Validate configuration and safeguards before starting any async tasks."""
    args = build_parser().parse_args(argv)
    secrets: Secrets | None = None
    try:
        config = load_config(args.config)
        secrets = load_secrets(Path(args.config).with_name(".env"))
        mode = args.mode or config.mode_defaults.mode
        symbol = args.symbol or config.exchange.symbols[0]
        if symbol not in config.exchange.symbols:
            raise ValueError("--symbol must be present in exchange.symbols")
        if mode == "live":
            validate_live_safeguards(mode, config, secrets)
        if mode == "backtest":
            if not args.from_date or not args.to_date:
                raise ValueError("backtest mode requires --from YYYY-MM-DD and --to YYYY-MM-DD")
            asyncio.run(_run_backtest(config, secrets, symbol, args.from_date, args.to_date))
        else:
            asyncio.run(_run_trading(config, secrets, mode, no_dashboard=args.no_dashboard, dashboard_mode=args.dashboard))
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        logger.error("{}", redact_secrets(str(exc), secrets))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
