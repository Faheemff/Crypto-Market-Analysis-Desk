"""Closed-candle, bounded-state, and REST gap-recovery feed checks."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import ccxt
import pytest

import core.data_feed as data_feed_module
from config import Timeframes, load_config
from core.data_feed import DataFeed, candle_from_ohlcv, timeframe_milliseconds
from core.utils import utc_now_ms


def _ohlcv(timestamp: int, price: int) -> list[Any]:
    return [timestamp, price, price + 2, price - 1, price + 1, 10]


def _single_market(config):
    """Keep deterministic feed tests scoped to their one fake contract."""
    return config.model_copy(update={"exchange": config.exchange.model_copy(update={"symbols": ["BTC/USDT:USDT"]})})


def test_live_trade_ticks_update_forming_candle_without_touching_closed_history() -> None:
    config = _single_market(load_config("config.yaml").model_copy(update={"timeframes": Timeframes(entry="1m", trend="1m", htf="1m")}))
    feed = DataFeed(FakeExchange([], []), config)
    symbol = config.exchange.symbols[0]
    feed._merge_live_trade(symbol, {"timestamp": 120_000, "price": 100, "amount": 2})
    feed._merge_live_trade(symbol, {"timestamp": 125_000, "price": 101, "amount": 3})

    forming = feed.forming_candles[(symbol, "1m")]
    assert forming is not None
    assert forming["t"] == 120_000
    assert (forming["o"], forming["h"], forming["l"], forming["c"]) == (100, 101, 100, 101)
    assert forming["v"] == 5
    assert feed.get_candles(symbol, "1m") == []


class FakeExchange:
    """Small ccxt-shaped stub for deterministic REST resync tests."""

    precisionMode = ccxt.TICK_SIZE

    def __init__(self, initial_rows: list[list[Any]], gap_fill_rows: list[list[Any]]) -> None:
        self.initial_rows = initial_rows
        self.gap_fill_rows = gap_fill_rows
        self.fetch_calls = 0

    async def load_markets(self) -> dict[str, Any]:
        return {"BTC/USDT:USDT": {"id": "BTC_USDT"}}

    def market(self, _symbol: str) -> dict[str, Any]:
        return {
            "limits": {"amount": {"min": 1}, "cost": {"min": 5}},
            "precision": {"amount": 1, "price": 0.1},
            "contractSize": 0.001,
        }

    async def fetch_ohlcv(self, _symbol: str, _timeframe: str, since: int | None = None, limit: int | None = None) -> list[list[Any]]:
        self.fetch_calls += 1
        return self.initial_rows if self.fetch_calls == 1 else self.gap_fill_rows


@pytest.mark.asyncio
async def test_warmup_excludes_forming_candle_and_resyncs_internal_gap() -> None:
    config = _single_market(load_config("config.yaml").model_copy(update={"timeframes": Timeframes(entry="1m", trend="1m", htf="1m")}))
    frame = timeframe_milliseconds(config.timeframes.entry)
    current_open = utc_now_ms() // frame * frame
    first = current_open - 4 * frame
    missing = current_open - 3 * frame
    second = current_open - 2 * frame
    third = current_open - frame
    forming = current_open
    initial = [_ohlcv(first, 100), _ohlcv(second, 102), _ohlcv(third, 103), _ohlcv(forming, 104)]
    recovered = [_ohlcv(missing, 101), _ohlcv(second, 102), _ohlcv(third, 103), _ohlcv(forming, 104)]
    feed = DataFeed(FakeExchange(initial, recovered), config)

    warmed = await feed.warmup()

    assert [candle.timestamp for candle in warmed[config.exchange.symbols[0]]] == [first, missing, second, third]
    assert all(candle.timestamp < forming for candle in warmed[config.exchange.symbols[0]])
    assert feed.market_metadata[config.exchange.symbols[0]].contract_size == Decimal("0.001")
    assert feed.market_metadata[config.exchange.symbols[0]].amount_step == Decimal("1")
    assert feed.events.qsize() == 1
    recovered_event = feed.events.get_nowait()
    assert recovered_event.kind == "candle"
    assert recovered_event.payload.timestamp == missing


@pytest.mark.asyncio
async def test_run_can_start_after_explicit_warmup_without_loading_markets_twice() -> None:
    class NoWarmupExchange:
        def __init__(self) -> None:
            self.load_calls = 0

        async def load_markets(self) -> dict[str, Any]:
            self.load_calls += 1
            raise AssertionError("warmup=False must not reload markets")

    config = _single_market(load_config("config.yaml").model_copy(update={"timeframes": Timeframes(entry="1m", trend="1m", htf="1h")}))
    exchange = NoWarmupExchange()
    feed = DataFeed(exchange, config)
    await feed.stop()

    await feed.run(warmup=False)

    assert exchange.load_calls == 0


@pytest.mark.asyncio
async def test_candle_stream_reconnect_resyncs_gap_without_duplicate_events(monkeypatch) -> None:
    class ReconnectingExchange:
        def __init__(self) -> None:
            self.watch_calls = 0
            self.frame = timeframe_milliseconds("1m")
            self.current_open = utc_now_ms() // self.frame * self.frame
            self.rows = [
                _ohlcv(self.current_open - 3 * self.frame, 100),
                _ohlcv(self.current_open - 2 * self.frame, 101),
                _ohlcv(self.current_open - self.frame, 102),
            ]

        async def fetch_ohlcv(self, _symbol: str, _timeframe: str, since: int | None = None, limit: int | None = None) -> list[list[Any]]:
            return self.rows

        async def watch_ohlcv(self, _symbol: str, _timeframe: str, limit: int | None = None) -> list[list[Any]]:
            self.watch_calls += 1
            if self.watch_calls == 1:
                raise OSError("simulated websocket disconnect")
            feed._stop.set()
            return self.rows

    config = _single_market(load_config("config.yaml").model_copy(update={"timeframes": Timeframes(entry="1m", trend="1m", htf="1m")}))
    exchange = ReconnectingExchange()
    feed = DataFeed(exchange, config)
    symbol = config.exchange.symbols[0]
    feed.candle_buffers[(symbol, "1m")].append(candle_from_ohlcv(exchange.rows[0]))
    monkeypatch.setattr(data_feed_module.random, "uniform", lambda _low, _high: 0.0)

    await feed._watch_candles(symbol, "1m")

    events: list = []
    while not feed.events.empty():
        events.append(feed.events.get_nowait())
    timestamps = [event.payload.timestamp for event in events]
    assert exchange.watch_calls == 2
    assert timestamps == [row[0] for row in exchange.rows[1:]]
    assert len(timestamps) == len(set(timestamps))
    assert [item.timestamp for item in feed.get_candles(symbol, "1m")] == [row[0] for row in exchange.rows]


def test_timeframe_conversion_and_stale_state() -> None:
    assert timeframe_milliseconds("15m") == 900_000
    config = _single_market(load_config("config.yaml").model_copy(update={"timeframes": Timeframes(entry="1m", trend="1m", htf="1m")}))
    feed = DataFeed(FakeExchange([], []), config)
    assert feed.stale(config.exchange.symbols[0])
