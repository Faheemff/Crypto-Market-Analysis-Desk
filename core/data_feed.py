"""MEXC Pro websocket feed with closed-candle filtering and REST gap recovery."""
from __future__ import annotations

import asyncio
import random
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
from typing import Any, Literal

from loguru import logger

from config import AppConfig, Secrets
from core.models import Candle, ExchangeMarket, FeedSnapshot
from core.utils import utc_now_ms


@dataclass(frozen=True)
class MarketEvent:
    """A closed candle, order-book update, or trade batch for a symbol."""

    kind: Literal["candle", "order_book", "trades"]
    symbol: str
    payload: Any
    timestamp: int
    timeframe: str | None = None


def timeframe_milliseconds(timeframe: str) -> int:
    """Convert a standard ccxt timeframe such as 1m or 4h to milliseconds."""
    units = {"s": 1_000, "m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
    try:
        amount, unit = int(timeframe[:-1]), timeframe[-1]
        return amount * units[unit]
    except (ValueError, KeyError, IndexError) as exc:
        raise ValueError(f"unsupported timeframe {timeframe!r}") from exc


def candle_from_ohlcv(row: list[Any]) -> Candle:
    """Validate one closed CCXT OHLCV row at the Decimal boundary."""
    if len(row) < 6:
        raise ValueError("OHLCV row must contain timestamp, O, H, L, C, and volume")
    return Candle(timestamp=int(row[0]), open=Decimal(str(row[1])), high=Decimal(str(row[2])), low=Decimal(str(row[3])), close=Decimal(str(row[4])), volume=Decimal(str(row[5])))


def _market_metadata(exchange: Any, symbol: str) -> ExchangeMarket:
    """Build precision/minimum metadata from the loaded CCXT market object."""
    market = exchange.market(symbol)
    limits = market.get("limits") or {}
    amount_limits = limits.get("amount") or {}
    cost_limits = limits.get("cost") or {}
    precision = market.get("precision") or {}
    amount_precision = precision.get("amount")
    price_precision = precision.get("price")
    import ccxt

    def increment(value: Any) -> Decimal | None:
        if value is None:
            return None
        if exchange.precisionMode == ccxt.TICK_SIZE:
            return Decimal(str(value)) if Decimal(str(value)) > 0 else None
        if exchange.precisionMode == ccxt.DECIMAL_PLACES:
            return Decimal(1).scaleb(-int(value))
        # Significant-digit precision does not define a fixed step. The exchange's
        # inspected amount_to_precision/price_to_precision helpers remain authoritative.
        return None

    amount_step = increment(amount_precision)
    price_tick = increment(price_precision)
    return ExchangeMarket(
        symbol=symbol,
        contract_size=Decimal(str(market.get("contractSize") or 1)),
        amount_step=amount_step,
        min_amount=Decimal(str(amount_limits["min"])) if amount_limits.get("min") is not None else None,
        min_notional=Decimal(str(cost_limits["min"])) if cost_limits.get("min") is not None else None,
        price_tick=price_tick,
    )


def create_mexc_pro(config: AppConfig, secrets: Secrets, *, authenticated: bool = False) -> Any:
    """Construct the inspected ccxt.pro MEXC client; credentials are added only when needed."""
    import ccxt.pro as ccxtpro

    options: dict[str, Any] = {"defaultType": config.exchange.market_type}
    kwargs: dict[str, Any] = {
        "enableRateLimit": True,
        "options": options,
    }
    if authenticated:
        if not secrets.mexc_api_key or not secrets.mexc_api_secret:
            raise ValueError("live mode requires MEXC_API_KEY and MEXC_API_SECRET")
        kwargs.update({"apiKey": secrets.mexc_api_key, "secret": secrets.mexc_api_secret})
    return ccxtpro.mexc(kwargs)


class DataFeed:
    """Maintain bounded candle/book/trade buffers and a queue of closed events."""

    def __init__(self, exchange: Any, config: AppConfig, *, trade_buffer_size: int = 5000, queue_size: int = 2000) -> None:
        self.exchange = exchange
        self.config = config
        self.symbols = list(config.exchange.symbols)
        self.timeframe = config.timeframes.entry
        self.timeframe_ms = timeframe_milliseconds(self.timeframe)
        self.timeframes = tuple(dict.fromkeys((config.timeframes.entry, config.timeframes.trend, config.timeframes.htf, *config.timeframes.charts)))
        self.candle_buffers: dict[tuple[str, str], deque[Candle]] = {
            (symbol, timeframe): deque(maxlen=config.candle_window)
            for symbol in self.symbols
            for timeframe in self.timeframes
        }
        self.candles: dict[str, deque[Candle]] = {symbol: self.candle_buffers[(symbol, self.timeframe)] for symbol in self.symbols}
        self.trade_buffers: dict[str, deque[dict[str, Any]]] = {symbol: deque(maxlen=trade_buffer_size) for symbol in self.symbols}
        self.forming_candles: dict[tuple[str, str], dict[str, Any] | None] = {
            (symbol, timeframe): None for symbol in self.symbols for timeframe in self.timeframes
        }
        self.books: dict[str, dict[str, Any] | None] = {symbol: None for symbol in self.symbols}
        self.last_update: dict[str, int | None] = {symbol: None for symbol in self.symbols}
        self.market_metadata: dict[str, ExchangeMarket] = {}
        self.events: asyncio.Queue[MarketEvent] = asyncio.Queue(maxsize=queue_size)
        self.monitor_events: asyncio.Queue[MarketEvent] = asyncio.Queue(maxsize=queue_size)
        self._stop = asyncio.Event()

    async def warmup(self) -> dict[str, list[Candle]]:
        """Load markets and the latest complete candles over REST before streaming."""
        markets = await self.exchange.load_markets()
        self.market_metadata = {symbol: _market_metadata(self.exchange, symbol) for symbol in self.symbols}
        now = utc_now_ms()
        for symbol in self.symbols:
            for timeframe in self.timeframes:
                frame_ms = timeframe_milliseconds(timeframe)
                rows = await self.exchange.fetch_ohlcv(symbol, timeframe, limit=self.config.candle_window)
                closed = [candle_from_ohlcv(row) for row in rows if int(row[0]) + frame_ms <= now]
                forming = next((row for row in reversed(rows) if int(row[0]) <= now < int(row[0]) + frame_ms), None)
                if forming is not None:
                    self._set_forming_candle(symbol, timeframe, forming, now)
                self._merge_candles(symbol, closed, timeframe)
                await self._resync(symbol, timeframe)
            if any(self.candle_buffers[(symbol, timeframe)] for timeframe in self.timeframes):
                self.last_update[symbol] = utc_now_ms()
        logger.info("Loaded {} exchange market(s); monitoring {} configured symbol(s)", len(markets), len(self.symbols))
        return {symbol: list(items) for symbol, items in self.candles.items()}

    def get_candles(self, symbol: str, timeframe: str) -> list[Candle]:
        """Return one bounded closed-candle window for a configured timeframe."""
        try:
            return list(self.candle_buffers[(symbol, timeframe)])
        except KeyError as exc:
            raise KeyError(f"unconfigured symbol/timeframe: {symbol} {timeframe}") from exc

    def stale(self, symbol: str, now_ms: int | None = None) -> bool:
        """Return true when no market update arrived within the configured freshness window."""
        last = self.last_update.get(symbol)
        return last is None or (now_ms if now_ms is not None else utc_now_ms()) - last > self.config.stale_after_sec * 1000

    def snapshot(self, symbol: str) -> FeedSnapshot:
        """Return a bounded copy of the latest feed state for strategy/display."""
        if symbol not in self.candles:
            raise KeyError(f"unconfigured symbol: {symbol}")
        trades = list(self.trade_buffers[symbol])
        return FeedSnapshot(symbol=symbol, candles=list(self.candles[symbol]), last_price=self._last_price(symbol), updated_at=self.last_update[symbol], stale=self.stale(symbol), order_book=self.books[symbol], trades=trades)

    def _last_price(self, symbol: str) -> Decimal | None:
        trade_buffer = self.trade_buffers[symbol]
        forming = self.forming_candles.get((symbol, self.timeframe))
        if forming is not None and (not trade_buffer or int(forming.get("updated_at", 0)) >= int(trade_buffer[-1].get("received_at", trade_buffer[-1].get("timestamp", 0)))):
            return Decimal(str(forming["c"]))
        if trade_buffer and trade_buffer[-1].get("price") is not None:
            return Decimal(str(trade_buffer[-1]["price"]))
        if self.candles[symbol]:
            return self.candles[symbol][-1].close
        return None

    def _set_forming_candle(self, symbol: str, timeframe: str, row: list[Any], updated_at: int) -> None:
        """Replace the provisional OHLCV bar without admitting it to strategy history."""
        if len(row) < 6:
            return
        timestamp = int(row[0])
        key = (symbol, timeframe)
        previous = self.forming_candles.get(key)
        if previous is not None and previous.get("t") == timestamp and int(previous.get("updated_at", 0)) > updated_at:
            return
        trade_volume = float(previous.get("_trade_volume", 0)) if previous and previous.get("t") == timestamp else 0.0
        exchange_volume = float(row[5] or 0)
        high = max(float(row[2]), float(previous["h"])) if previous and previous.get("t") == timestamp else float(row[2])
        low = min(float(row[3]), float(previous["l"])) if previous and previous.get("t") == timestamp else float(row[3])
        self.forming_candles[key] = {
            "t": timestamp,
            "o": float(row[1]),
            "h": high,
            "l": low,
            "c": float(row[4]),
            "v": max(exchange_volume, trade_volume),
            "live": True,
            "updated_at": updated_at,
            "_exchange_volume": exchange_volume,
            "_trade_volume": trade_volume,
        }

    def _merge_live_trade(self, symbol: str, trade: dict[str, Any]) -> None:
        """Use each live trade to move the open candle between exchange kline updates."""
        try:
            timestamp = int(trade["timestamp"])
            received_at = int(trade.get("received_at") or timestamp)
            price = float(trade["price"])
            amount = max(0.0, float(trade.get("amount") or 0))
        except (KeyError, TypeError, ValueError):
            return
        if not isfinite(price) or price <= 0:
            return
        for timeframe in self.timeframes:
            frame_ms = timeframe_milliseconds(timeframe)
            candle_open = timestamp // frame_ms * frame_ms
            closed = self.candle_buffers[(symbol, timeframe)]
            if closed and candle_open <= closed[-1].timestamp:
                continue
            key = (symbol, timeframe)
            current = self.forming_candles.get(key)
            if current is not None and current["t"] > candle_open:
                continue
            if current is None or current["t"] < candle_open:
                current = {
                    "t": candle_open, "o": price,
                    "h": price, "l": price, "c": price, "v": amount,
                    "live": True, "updated_at": received_at,
                    "_exchange_volume": 0.0, "_trade_volume": amount,
                }
                self.forming_candles[key] = current
                continue
            if received_at < int(current.get("updated_at", 0)):
                continue
            trade_volume = float(current.get("_trade_volume", 0)) + amount
            exchange_volume = float(current.get("_exchange_volume", 0))
            current.update({
                "h": max(float(current["h"]), price),
                "l": min(float(current["l"]), price),
                "c": price,
                "v": max(exchange_volume, trade_volume),
                "updated_at": received_at,
                "_trade_volume": trade_volume,
            })

    def _merge_candles(self, symbol: str, candles: list[Candle], timeframe: str | None = None) -> list[Candle]:
        """Dedupe by candle open timestamp and maintain chronological order."""
        selected_timeframe = timeframe or self.timeframe
        buffer = self.candle_buffers[(symbol, selected_timeframe)]
        existing = {item.timestamp: item for item in buffer}
        added: list[Candle] = []
        for candle in candles:
            if candle.timestamp not in existing:
                added.append(candle)
            existing[candle.timestamp] = candle
        buffer.clear()
        buffer.extend(existing[key] for key in sorted(existing)[-self.config.candle_window :])
        return added

    async def _publish(self, event: MarketEvent) -> None:
        """Queue an event, applying backpressure instead of dropping closed candles."""
        await self.events.put(event)
        await self.monitor_events.put(event)

    def _first_gap_since(self, symbol: str, timeframe: str | None = None) -> int | None:
        """Find the oldest missing candle time, including gaps inside the rolling window."""
        selected_timeframe = timeframe or self.timeframe
        frame_ms = timeframe_milliseconds(selected_timeframe)
        candles = list(self.candle_buffers[(symbol, selected_timeframe)])
        for left, right in zip(candles, candles[1:]):
            if right.timestamp > left.timestamp + frame_ms:
                return left.timestamp + frame_ms
        return candles[-1].timestamp + frame_ms if candles else None

    async def _resync(self, symbol: str, timeframe: str | None = None) -> None:
        """Fetch missing internal or trailing candles after startup or reconnect."""
        selected_timeframe = timeframe or self.timeframe
        frame_ms = timeframe_milliseconds(selected_timeframe)
        since = self._first_gap_since(symbol, selected_timeframe)
        rows = await self.exchange.fetch_ohlcv(symbol, selected_timeframe, since=since, limit=self.config.candle_window)
        now = utc_now_ms()
        synced = [candle_from_ohlcv(row) for row in rows if int(row[0]) + frame_ms <= now]
        added = self._merge_candles(symbol, synced, selected_timeframe)
        for candle in added:
            await self._publish(MarketEvent("candle", symbol, candle, utc_now_ms(), selected_timeframe))

    async def _watch_candles(self, symbol: str, timeframe: str | None = None) -> None:
        """Stream OHLCV and publish each newly closed candle exactly once."""
        selected_timeframe = timeframe or self.timeframe
        frame_ms = timeframe_milliseconds(selected_timeframe)
        delay = 0.5
        while not self._stop.is_set():
            try:
                rows = await self.exchange.watch_ohlcv(symbol, selected_timeframe, limit=self.config.candle_window)
                now = utc_now_ms()
                complete = [candle_from_ohlcv(row) for row in rows if int(row[0]) + frame_ms <= now]
                forming = next((row for row in reversed(rows) if int(row[0]) <= now < int(row[0]) + frame_ms), None)
                if forming is not None:
                    self._set_forming_candle(symbol, selected_timeframe, forming, now)
                for candle in self._merge_candles(symbol, complete, selected_timeframe):
                    await self._publish(MarketEvent("candle", symbol, candle, now, selected_timeframe))
                if complete:
                    current = self.forming_candles.get((symbol, selected_timeframe))
                    if current is not None and current["t"] <= complete[-1].timestamp:
                        self.forming_candles[(symbol, selected_timeframe)] = None
                if self._has_gap(symbol, selected_timeframe):
                    await self._resync(symbol, selected_timeframe)
                self.last_update[symbol] = now
                delay = 0.5
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Candle stream for {} disconnected ({})", symbol, type(exc).__name__)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30)
                try:
                    await self._resync(symbol, selected_timeframe)
                except asyncio.CancelledError:
                    raise
                except Exception as sync_exc:
                    logger.warning("Candle REST resync for {} failed ({})", symbol, type(sync_exc).__name__)

    def _has_gap(self, symbol: str, timeframe: str | None = None) -> bool:
        """Return whether adjacent candle opens skip one or more timeframe intervals."""
        selected_timeframe = timeframe or self.timeframe
        frame_ms = timeframe_milliseconds(selected_timeframe)
        candles = self.candle_buffers[(symbol, selected_timeframe)]
        return any(right.timestamp > left.timestamp + frame_ms for left, right in zip(candles, list(candles)[1:]))

    async def _watch_book(self, symbol: str) -> None:
        """Continuously publish order-book snapshots, reconnecting after transport errors."""
        delay = 0.5
        while not self._stop.is_set():
            try:
                book = await self.exchange.watch_order_book(symbol, self.config.microstructure.ob_depth_levels)
                self.books[symbol] = book
                timestamp = utc_now_ms()
                self.last_update[symbol] = timestamp
                await self._publish(MarketEvent("order_book", symbol, book, timestamp))
                delay = 0.5
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Order-book stream for {} disconnected ({})", symbol, type(exc).__name__)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30)

    async def _watch_trades(self, symbol: str) -> None:
        """Continuously maintain a fixed-size recent trade buffer."""
        delay = 0.5
        while not self._stop.is_set():
            try:
                trades = await self.exchange.watch_trades(symbol)
                timestamp = utc_now_ms()
                for trade in trades:
                    normalized = {"timestamp": int(trade.get("timestamp") or timestamp), "received_at": timestamp, "side": trade.get("side"), "amount": trade.get("amount"), "price": trade.get("price")}
                    self.trade_buffers[symbol].append(normalized)
                    self._merge_live_trade(symbol, normalized)
                if trades:
                    self.last_update[symbol] = timestamp
                    await self._publish(MarketEvent("trades", symbol, trades, timestamp))
                delay = 0.5
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Trade stream for {} disconnected ({})", symbol, type(exc).__name__)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30)

    async def run(self, *, warmup: bool = True) -> None:
        """Warm up, run independent websocket consumers, and cancel cleanly on stop."""
        if warmup:
            await self.warmup()
        async with asyncio.TaskGroup() as group:
            tasks = []
            for symbol in self.symbols:
                tasks.extend(group.create_task(self._watch_candles(symbol, timeframe)) for timeframe in self.timeframes)
                tasks.extend((group.create_task(self._watch_book(symbol)), group.create_task(self._watch_trades(symbol))))
            await self._stop.wait()
            for task in tasks:
                task.cancel()

    async def stop(self) -> None:
        """Request shutdown of all websocket feed tasks."""
        self._stop.set()
