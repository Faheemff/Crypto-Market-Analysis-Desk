"""Mocked paper startup and kill-switch shutdown exercise the CLI task wiring."""
from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest

import main as scalper_main
from config import Secrets, load_config
from core.data_feed import MarketEvent
from core.models import Candle, ExchangeMarket, FeedSnapshot


class FakeDatabase:
    def __init__(self, _url: str) -> None:
        self.closed = False

    def initialize(self) -> None:
        return None

    def load_risk_state(self):
        return None

    async def persist_risk_state(self, **_state) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeExchange:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class FakeFeed:
    def __init__(self, _exchange, config) -> None:
        self.symbol = config.exchange.symbols[0]
        self.timeframe = config.timeframes.entry
        self.timeframe_ms = 60_000
        self.events: asyncio.Queue = asyncio.Queue()
        self.monitor_events: asyncio.Queue = asyncio.Queue()
        self.market_metadata = {self.symbol: ExchangeMarket(symbol=self.symbol, amount_step=Decimal("0.001"), price_tick=Decimal("0.01"), min_amount=Decimal("0.001"), min_notional=Decimal("5"))}
        self._stop = asyncio.Event()
        self.run_started = False
        self.candle = Candle(timestamp=60_000, open=100, high=101, low=99, close=100, volume=1)

    async def warmup(self) -> dict:
        return {self.symbol: [self.candle]}

    def get_candles(self, _symbol: str, _timeframe: str) -> list[Candle]:
        return [self.candle]

    def snapshot(self, _symbol: str) -> FeedSnapshot:
        return FeedSnapshot(
            symbol=self.symbol,
            candles=[self.candle],
            last_price=self.candle.close,
            updated_at=120_000,
            stale=False,
            order_book={"bids": [["99.9", "1"]], "asks": [["100.1", "1"]]},
            trades=[{"timestamp": 120_000, "side": "buy", "amount": "1", "price": "100"}],
        )

    async def stop(self) -> None:
        self._stop.set()

    async def run(self, *, warmup: bool = True) -> None:
        assert warmup is False
        self.run_started = True
        Path("STOP").write_text("", encoding="utf-8")
        await self.monitor_events.put(MarketEvent(
            kind="trades",
            symbol=self.symbol,
            payload=[{"price": "100", "amount": "1", "timestamp": 120_000}],
            timestamp=120_000,
        ))
        await self._stop.wait()


class FakePaperExecutor:
    instances: list["FakePaperExecutor"] = []

    def __init__(self, _config, *, database=None) -> None:
        self.database = database
        self.trades = []
        self.pending = {}
        self.last_prices = {}
        self.shutdown_reason = None
        self.processed_trades: list[tuple[str, Decimal, Decimal]] = []
        self.__class__.instances.append(self)

    async def get_positions(self) -> list:
        return []

    async def get_balance(self) -> Decimal:
        return Decimal("1000")

    async def on_trade(self, symbol: str, price: Decimal, amount: Decimal, *, timestamp_ms: int | None = None) -> list:
        self.processed_trades.append((symbol, price, amount))
        return []

    async def close_all_positions(self, reason: str = "shutdown") -> list:
        self.shutdown_reason = reason
        return []


@pytest.mark.asyncio
async def test_paper_startup_does_not_block_and_stop_cleans_up(monkeypatch, tmp_path) -> None:
    config = load_config(Path(__file__).resolve().parents[1] / "config.yaml")
    config = config.model_copy(update={"exchange": config.exchange.model_copy(update={"symbols": ["BTC/USDT:USDT"]})})
    monkeypatch.chdir(tmp_path)
    FakePaperExecutor.instances.clear()
    exchange = FakeExchange()
    database_instances: list[FakeDatabase] = []
    feed_instances: list[FakeFeed] = []

    def make_database(url: str) -> FakeDatabase:
        instance = FakeDatabase(url)
        database_instances.append(instance)
        return instance

    def make_feed(exchange_arg, config) -> FakeFeed:
        instance = FakeFeed(exchange_arg, config)
        feed_instances.append(instance)
        return instance

    monkeypatch.setattr(scalper_main, "Database", make_database)
    monkeypatch.setattr(scalper_main, "create_mexc_pro", lambda _config, _secrets, **_kwargs: exchange)
    monkeypatch.setattr(scalper_main, "DataFeed", make_feed)
    monkeypatch.setattr(scalper_main, "PaperExecutor", FakePaperExecutor)

    await scalper_main._run_trading(config, Secrets(), "paper", no_dashboard=True)

    assert feed_instances[0].run_started is True
    assert feed_instances[0]._stop.is_set()
    assert FakePaperExecutor.instances[0].last_prices == {"BTC/USDT:USDT": Decimal("100")}
    assert FakePaperExecutor.instances[0].processed_trades == [("BTC/USDT:USDT", Decimal("100"), Decimal("1"))]
    assert FakePaperExecutor.instances[0].shutdown_reason == "shutdown"
    assert database_instances[0].closed is True
    assert exchange.closed is True
