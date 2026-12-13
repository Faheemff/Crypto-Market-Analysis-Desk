"""Live chart registry and reconnecting crypto/Forex OHLCV subscriptions."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import random
import time
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from multi_chart.data_feed import CompositeFeed, Candle, TIMEFRAME_MS, candle_close_ms
from multi_chart.indicators import calculate_indicators
from multi_chart.signal_engine import evaluate_signal, market_trend
from multi_chart.storage import SignalStore
from multi_chart.structure import analyze_structure


MAX_CHARTS = 24
DEFAULT_CHARTS = (("BTC/USDT", "5m"), ("ETH/USDT", "15m"), ("SOL/USDT", "1m"))
# Biquote's public rolling Forex history currently returns enough closed bars for
# the EMA200 rules only on 1m, and its 5m series can confirm that entry timeframe.
FX_TIMEFRAMES = {"1m"}


def higher_timeframe(timeframe: str, symbol: str = "") -> str:
    """Choose a fixed higher timeframe available from the selected market feed."""
    if symbol.startswith("FX:"):
        mapping = {"1m": "5m", "5m": "15m", "15m": "1h", "30m": "1h", "1h": "4h", "4h": "1d"}
        if timeframe not in mapping:
            raise ValueError("The Forex feed has no higher supported confirmation timeframe for this interval")
        return mapping[timeframe]
    if timeframe in {"1m", "3m", "5m"}:
        return "15m"
    if timeframe in {"15m", "30m"}:
        return "1h"
    if timeframe in {"1h", "2h", "4h", "6h", "8h", "12h"}:
        return "1d"
    if timeframe in {"1d", "3d"}:
        return "1w"
    if timeframe == "1w":
        return "1M"
    raise ValueError("Monthly charts have no larger supported timeframe for confirmation")


def chart_identifier(symbol: str, timeframe: str) -> str:
    """Stable chart key so its history survives removal/re-add and app restarts."""
    digest = hashlib.sha1(f"{symbol}|{timeframe}".encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
    return f"chart-{digest}"


def validate_chart_request(payload: Any, markets: set[str]) -> tuple[str, str]:
    """Validate user-selected pair/timeframe without accepting arbitrary URLs."""
    if not isinstance(payload, dict):
        raise ValueError("Request body must be a JSON object")
    symbol = payload.get("symbol")
    timeframe = payload.get("timeframe")
    if not isinstance(symbol, str) or symbol not in markets:
        raise ValueError("Choose an active listed crypto or Forex pair")
    if not isinstance(timeframe, str) or timeframe not in TIMEFRAME_MS:
        raise ValueError("Choose a supported candle timeframe")
    if symbol.startswith("FX:") and timeframe not in FX_TIMEFRAMES - {"1d"}:
        raise ValueError("Forex signals support 1m charts only; the public feed has insufficient EMA200 history on larger intervals")
    higher_timeframe(timeframe, symbol)
    return symbol, timeframe


@dataclass(slots=True)
class ChartSession:
    id: str
    symbol: str
    timeframe: str
    candles: list[Candle] = field(default_factory=list)
    forming: Candle | None = None
    trend: str = "RANGE"
    connected: bool = False
    updated_at: int | None = None
    task: asyncio.Task[None] | None = None
    higher_timeframe: str = "15m"
    higher_candles: list[Candle] = field(default_factory=list)
    higher_connected: bool = False
    higher_task: asyncio.Task[None] | None = None
    preview_task: asyncio.Task[None] | None = None
    higher_trend: str = "RANGE"
    indicators: dict[str, list[float | None]] = field(default_factory=dict)
    structure: dict[str, Any] = field(default_factory=dict)
    signal: dict[str, Any] | None = None
    preview: dict[str, Any] | None = None
    active_plan: dict[str, Any] | None = None
    signal_log: list[dict[str, Any]] = field(default_factory=list)
    last_decision_candle_ts: int | None = None
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def source(self) -> str:
        return "BIQUOTE FX" if self.symbol.startswith("FX:") else "BINANCE SPOT"

    @property
    def display_symbol(self) -> str:
        if not self.symbol.startswith("FX:"):
            return self.symbol
        raw = self.symbol.removeprefix("FX:")
        base = raw.split("_")[0]
        return f"{base[:3]}/{base[3:]}" if len(base) == 6 else raw

    def signal_window_open(self, now_ms: int | None = None) -> bool:
        """A stored decision is actionable only during its immediately following bar."""
        if not self.signal or self.signal.get("side") not in {"BUY", "SELL"}:
            return False
        opened = self.signal.get("next_candle_at")
        if opened is None:
            return False
        current = now_ms if now_ms is not None else int(time.time() * 1000)
        return int(opened) <= current < candle_close_ms(int(opened), self.timeframe)

    def refresh_analysis(self) -> None:
        """Refresh overlays from closed bars only; the in-progress bar is excluded."""
        self.indicators = calculate_indicators(self.candles)
        self.structure = analyze_structure(self.candles, self.indicators.get("atr14"))
        self.trend = market_trend(self.candles)
        self.higher_trend = market_trend(self.higher_candles)

    def as_dict(self) -> dict[str, Any]:
        price = self.forming.c if self.forming else (self.candles[-1].c if self.candles else None)
        now_ms = int(time.time() * 1000)
        fresh = self.connected and self.updated_at is not None and now_ms - self.updated_at <= 30_000
        actionable = self.signal_window_open(now_ms) and fresh
        return {
            "id": self.id, "symbol": self.symbol, "display_symbol": self.display_symbol,
            "source": self.source, "timeframe": self.timeframe,
            "price": price, "trend": self.trend, "connected": self.connected, "fresh": fresh,
            "signal_active": actionable,
            "higher_timeframe": self.higher_timeframe, "higher_trend": self.higher_trend,
            "updated_at": self.updated_at,
            "candles": [item.as_dict() for item in self.candles],
            "forming": self.forming.as_dict() if self.forming else None,
            "indicators": self.indicators, "structure": self.structure,
            "signal": self.signal, "preview": self.preview,
            "active_plan": self.active_plan if actionable else None,
            "signal_log": self.signal_log[-100:], "stats": self.stats,
        }


def live_preview(chart: ChartSession, now_ms: int) -> dict[str, Any]:
    """Provisional score from the current unclosed candle; never writes a signal or outcome."""
    stale = not chart.connected or chart.updated_at is None or now_ms - chart.updated_at > 30_000
    if stale or not chart.higher_connected:
        reason = "Live candle feed is stale or reconnecting" if stale else "Higher-timeframe feed is stale or reconnecting"
        return {
            "symbol": chart.symbol, "timeframe": chart.timeframe, "side": "WAIT", "score": 0,
            "entry": None, "stop_loss": None, "take_profit": None, "rr": None,
            "reasons": [reason, "Wait for fresh exchange data"], "provisional": True, "as_of": now_ms,
        }
    if chart.forming is None:
        return {
            "symbol": chart.symbol, "timeframe": chart.timeframe, "side": "WAIT", "score": 0,
            "entry": None, "stop_loss": None, "take_profit": None, "rr": None,
            "reasons": ["Waiting for the current forming candle"], "provisional": True, "as_of": now_ms,
        }
    if candle_close_ms(chart.forming.t, chart.timeframe) <= now_ms:
        return {
            "symbol": chart.symbol, "timeframe": chart.timeframe, "side": "WAIT", "score": 0,
            "entry": None, "stop_loss": None, "take_profit": None, "rr": None,
            "reasons": ["Current candle is closing; waiting for exchange confirmation"],
            "provisional": True, "as_of": now_ms,
        }
    combined = list(chart.candles)
    if not combined or chart.forming.t > combined[-1].t:
        combined.append(chart.forming)
    closed_higher = [bar for bar in chart.higher_candles if candle_close_ms(bar.t, chart.higher_timeframe) <= now_ms]
    result = evaluate_signal(combined, closed_higher, timeframe=chart.timeframe, symbol=chart.display_symbol)
    return {**result, "provisional": True, "as_of": now_ms}


class ChartService:
    """Own user chart cards, candle history and one stream worker per chart."""

    def __init__(self, feed: CompositeFeed | None = None, store: SignalStore | None = None) -> None:
        self.feed = feed or CompositeFeed()
        self.store = store or SignalStore()
        self.markets: list[dict[str, str]] = []
        self.market_symbols: set[str] = set()
        self.charts: dict[str, ChartSession] = {}
        self.clients: set[web.WebSocketResponse] = set()

    async def initialize(self) -> None:
        self.markets = await self.feed.load_markets()
        self.market_symbols = {item["symbol"] for item in self.markets}
        saved = self.store.chart_configs()
        if saved:
            for chart in saved[:MAX_CHARTS]:
                try:
                    await self.add_chart(chart, chart_id=chart["chart_id"], publish=False, persist=False)
                except ValueError:
                    self.store.remove_chart(chart["chart_id"])
        else:
            defaults = [item for item in DEFAULT_CHARTS if item[0] in self.market_symbols]
            for symbol, timeframe in defaults:
                await self.add_chart({"symbol": symbol, "timeframe": timeframe}, publish=False)
        if not self.charts:
            symbol = next(iter(sorted(self.market_symbols)), None)
            if symbol is None:
                raise RuntimeError("No active crypto or Forex pairs were returned by the configured feeds")
            await self.add_chart({"symbol": symbol, "timeframe": "5m"}, publish=False)

    async def add_chart(self, payload: Any, *, chart_id: str | None = None, publish: bool = True, persist: bool = True) -> ChartSession:
        symbol, timeframe = validate_chart_request(payload, self.market_symbols)
        if len(self.charts) >= MAX_CHARTS:
            raise ValueError(f"Dashboard limit is {MAX_CHARTS} charts")
        if any(chart.symbol == symbol and chart.timeframe == timeframe for chart in self.charts.values()):
            raise ValueError("That symbol and timeframe are already on the dashboard")
        history, forming = await self.feed.fetch_history(symbol, timeframe, limit=500)
        higher_tf = higher_timeframe(timeframe, symbol)
        higher_history, higher_forming = await self.feed.fetch_history(symbol, higher_tf, limit=500)
        stable_id = chart_id or chart_identifier(symbol, timeframe)
        chart = ChartSession(stable_id, symbol, timeframe, history[-500:], forming, connected=forming is not None,
                             updated_at=int(time.time() * 1000), higher_timeframe=higher_tf,
                             higher_candles=higher_history[-500:],
                             higher_connected=higher_forming is not None or not symbol.startswith("FX:"))
        chart.refresh_analysis()
        for candle in chart.candles:
            self.store.track_closed_candle(chart.id, candle)
        chart.signal_log = self.store.recent_signals(chart.id, 100)
        chart.signal = self.store.latest_decision(chart.id)
        chart.active_plan = None
        if chart.signal and chart.candles and chart.signal["candle_ts"] == chart.candles[-1].t:
            chart.last_decision_candle_ts = chart.signal["candle_ts"]
            if chart.signal_window_open() and chart.connected:
                chart.active_plan = chart.signal
        else:
            self.evaluate_closed_bar(chart)
        chart.stats = self.store.stats(chart.id)
        self.charts[chart.id] = chart
        chart.task = asyncio.create_task(self.watch_chart(chart), name=f"chart-{chart.id}")
        chart.higher_task = asyncio.create_task(self.watch_higher(chart), name=f"chart-higher-{chart.id}")
        chart.preview_task = asyncio.create_task(self.preview_chart(chart), name=f"preview-{chart.id}")
        if persist:
            self.store.save_chart(chart.id, symbol, timeframe)
        if publish:
            await self.publish({"type": "chart_added", "chart": chart.as_dict()})
        return chart

    async def remove_chart(self, chart_id: str) -> bool:
        chart = self.charts.pop(chart_id, None)
        if chart is None:
            return False
        tasks = [task for task in (chart.task, chart.higher_task, chart.preview_task) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.store.remove_chart(chart_id)
        await self.publish({"type": "chart_removed", "chart_id": chart_id})
        return True

    async def watch_chart(self, chart: ChartSession) -> None:
        delay = 0.5
        while True:
            try:
                updates = await self.feed.watch_ohlcv(chart.symbol, chart.timeframe)
                now_ms = int(time.time() * 1000)
                chart.connected = True
                chart.updated_at = now_ms
                for candle in updates:
                    if candle_close_ms(candle.t, chart.timeframe) <= now_ms:
                        if not chart.candles or candle.t > chart.candles[-1].t:
                            chart.candles.append(candle)
                            chart.candles = chart.candles[-500:]
                            chart.forming = None
                            outcomes = self.store.track_closed_candle(chart.id, candle)
                            chart.refresh_analysis()
                            self.evaluate_closed_bar(chart, now_ms)
                            chart.stats = self.store.stats(chart.id)
                            await self.publish({"type": "candle_closed", "chart_id": chart.id, "candle": candle.as_dict(), "updated_at": now_ms, "trend": chart.trend, "higher_trend": chart.higher_trend, "indicators": chart.indicators, "structure": chart.structure, "signal": chart.signal, "active_plan": chart.active_plan, "signal_active": chart.signal_window_open(now_ms), "signal_log": chart.signal_log[-100:], "stats": chart.stats, "outcomes": outcomes})
                    elif candle.t > (chart.candles[-1].t if chart.candles else 0):
                        chart.forming = candle
                        chart.active_plan = chart.signal if chart.signal_window_open(now_ms) else None
                        await self.publish({"type": "candle_update", "chart_id": chart.id, "candle": candle.as_dict(), "updated_at": now_ms, "active_plan": chart.active_plan, "signal_active": chart.signal_window_open(now_ms) and chart.connected})
                delay = 0.5
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                chart.connected = False
                chart.active_plan = None
                await self.publish({"type": "chart_connection", "chart_id": chart.id, "connected": False, "detail": type(exc).__name__})
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30)

    async def preview_chart(self, chart: ChartSession) -> None:
        """Re-score the forming candle once per second; previews are never persisted."""
        while True:
            try:
                await asyncio.sleep(1)
                now_ms = int(time.time() * 1000)
                snapshot = copy.copy(chart)
                snapshot.candles = list(chart.candles)
                snapshot.higher_candles = list(chart.higher_candles)
                preview = await asyncio.to_thread(live_preview, snapshot, now_ms)
                chart.preview = preview
                await self.publish({"type": "preview_update", "chart_id": chart.id, "preview": preview})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                chart.preview = {
                    "symbol": chart.symbol, "timeframe": chart.timeframe, "side": "WAIT", "score": 0,
                    "entry": None, "stop_loss": None, "take_profit": None, "rr": None,
                    "reasons": [f"Live preview unavailable ({type(exc).__name__})"],
                    "provisional": True, "as_of": int(time.time() * 1000),
                }
                await self.publish({"type": "preview_update", "chart_id": chart.id, "preview": chart.preview})

    def evaluate_closed_bar(self, chart: ChartSession, now_ms: int | None = None) -> dict[str, Any] | None:
        """Record one immutable next-bar decision for each newly completed chart candle."""
        if not chart.candles:
            return None
        latest = chart.candles[-1]
        if chart.last_decision_candle_ts == latest.t:
            return chart.signal
        existing = self.store.decision_for_candle(chart.id, latest.t)
        if existing is not None:
            chart.signal = existing
            chart.last_decision_candle_ts = latest.t
            return existing
        close_boundary = candle_close_ms(latest.t, chart.timeframe)
        higher = [bar for bar in chart.higher_candles if candle_close_ms(bar.t, chart.higher_timeframe) <= close_boundary]
        if chart.higher_connected:
            decision = evaluate_signal(chart.candles, higher, timeframe=chart.timeframe, symbol=chart.display_symbol)
        else:
            decision = {
                "symbol": chart.symbol, "timeframe": chart.timeframe, "side": "WAIT", "score": 0,
                "entry": None, "stop_loss": None, "take_profit": None, "rr": None,
                "reasons": ["Higher-timeframe feed is disconnected", "Wait for fresh trend confirmation"],
                "candle_ts": latest.t, "next_candle_at": close_boundary,
                "trend": chart.trend, "higher_trend": "STALE", "factor_scores": {},
            }
        current_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        if current_ms >= candle_close_ms(close_boundary, chart.timeframe) and decision["side"] != "WAIT":
            decision = {
                **decision, "side": "WAIT", "entry": None, "stop_loss": None,
                "take_profit": None, "rr": None,
                "reasons": ["Signal window passed during feed recovery", "Wait for the next closed-candle decision"],
            }
        stored = self.store.record_signal(chart.id, decision, current_ms)
        chart.last_decision_candle_ts = latest.t
        chart.signal = stored
        chart.signal_log = self.store.recent_signals(chart.id, 100)
        chart.active_plan = stored if stored["side"] in {"BUY", "SELL"} else None
        return stored

    async def watch_higher(self, chart: ChartSession) -> None:
        """Keep the closed higher-timeframe trend current for the next base-bar signal."""
        delay = 0.5
        frame = chart.higher_timeframe
        frame_ms = TIMEFRAME_MS[frame]
        while True:
            try:
                updates = await self.feed.watch_ohlcv(chart.symbol, frame)
                now_ms = int(time.time() * 1000)
                for candle in updates:
                    if candle_close_ms(candle.t, frame) <= now_ms and (not chart.higher_candles or candle.t > chart.higher_candles[-1].t):
                        chart.higher_candles.append(candle)
                        chart.higher_candles = chart.higher_candles[-500:]
                chart.higher_connected = True
                chart.higher_trend = market_trend(chart.higher_candles)
                await self.publish({"type": "higher_update", "chart_id": chart.id, "higher_trend": chart.higher_trend, "higher_timeframe": frame})
                delay = 0.5
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                chart.higher_connected = False
                await self.publish({"type": "chart_connection", "chart_id": chart.id, "connected": chart.connected, "higher_connected": False, "detail": type(exc).__name__})
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30)

    async def publish(self, message: dict[str, Any]) -> None:
        disconnected = []
        for client in tuple(self.clients):
            try:
                await client.send_str(json.dumps(message, separators=(",", ":")))
            except (ConnectionError, RuntimeError):
                disconnected.append(client)
        for client in disconnected:
            self.clients.discard(client)

    async def close(self) -> None:
        tasks = [task for chart in self.charts.values() for task in (chart.task, chart.higher_task, chart.preview_task) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.charts.clear()
        for client in tuple(self.clients):
            await client.close(code=web.WSCloseCode.GOING_AWAY, message=b"dashboard stopped")
        self.clients.clear()
        await self.feed.close()
        self.store.close()

