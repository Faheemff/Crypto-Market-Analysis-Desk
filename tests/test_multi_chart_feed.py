"""Data validation for the independent Binance multi-chart app."""
from __future__ import annotations

import pytest

from multi_chart.data_feed import BinanceFeed, BiquoteFeed, Candle, TIMEFRAME_MS, candle_close_ms, split_closed_candles
from multi_chart.service import ChartSession, ChartService, higher_timeframe, validate_chart_request
from multi_chart.storage import SignalStore
from multi_chart.server import create_app


def test_binance_ohlcv_conversion_and_supported_timeframes() -> None:
    candle = Candle.from_ohlcv([1_700_000_000_000, "10", "12", "9", "11", "25"])
    assert candle.as_dict() == {"t": 1_700_000_000_000, "o": 10.0, "h": 12.0, "l": 9.0, "c": 11.0, "v": 25.0}
    assert TIMEFRAME_MS["1m"] == 60_000
    assert TIMEFRAME_MS["1d"] == 86_400_000
    assert candle_close_ms(1_700_000_000_000, "1m") == 1_700_000_060_000


@pytest.mark.parametrize("row", [
    [1, 10, 9, 11, 10, 1],
    [1, 10, 11, 9, 12, 1],
    [1, 10, 11, 9, 10, -1],
    [1, 10, float("nan"), 9, 10, 1],
])
def test_binance_ohlcv_conversion_rejects_invalid_candles(row) -> None:
    with pytest.raises(ValueError):
        Candle.from_ohlcv(row)


def test_monthly_candle_uses_next_calendar_month() -> None:
    assert candle_close_ms(1_704_067_200_000, "1M") == 1_706_745_600_000


def test_history_split_never_sends_forming_candle_to_the_strategy_buffer() -> None:
    minute = 1_700_000_000_000
    rows = [[minute, 10, 12, 9, 11, 2], [minute + 60_000, 11, 13, 10, 12, 3]]
    closed, forming = split_closed_candles(rows, "1m", minute + 75_000)
    assert [bar.t for bar in closed] == [minute]
    assert forming is not None and forming.t == minute + 60_000


def test_chart_selection_validates_symbol_and_timeframe() -> None:
    assert validate_chart_request({"symbol": "BTC/USDT", "timeframe": "5m"}, {"BTC/USDT"}) == ("BTC/USDT", "5m")
    with pytest.raises(ValueError, match="active listed"):
        validate_chart_request({"symbol": "NOT-A-MARKET", "timeframe": "5m"}, {"BTC/USDT"})
    assert validate_chart_request({"symbol": "FX:EURUSD", "timeframe": "1m"}, {"FX:EURUSD"}) == ("FX:EURUSD", "1m")
    with pytest.raises(ValueError, match="Forex signals support"):
        validate_chart_request({"symbol": "FX:EURUSD", "timeframe": "5m"}, {"FX:EURUSD"})
    with pytest.raises(ValueError, match="timeframe"):
        validate_chart_request({"symbol": "BTC/USDT", "timeframe": "2m"}, {"BTC/USDT"})


@pytest.mark.asyncio
async def test_binance_catalog_includes_all_active_spot_quote_currencies_only() -> None:
    class FakeExchange:
        async def load_markets(self):
            return {
                "BTC/USDT": {"spot": True, "active": True, "base": "BTC", "quote": "USDT"},
                "ETH/BTC": {"spot": True, "active": True, "base": "ETH", "quote": "BTC"},
                "ETH/USDC": {"spot": True, "active": True, "base": "ETH", "quote": "USDC"},
                "SOL/USDT:USDT": {"spot": False, "active": True, "base": "SOL", "quote": "USDT"},
                "OLD/USDT": {"spot": True, "active": False, "base": "OLD", "quote": "USDT"},
            }

    feed = BinanceFeed(exchange=FakeExchange())
    markets = await feed.load_markets()
    assert {item["symbol"] for item in markets} == {"BTC/USDT", "ETH/BTC", "ETH/USDC"}
    assert all(item["source"] == "BINANCE SPOT" for item in markets)


def test_chart_payload_has_title_fields_and_candles() -> None:
    candle = Candle.from_ohlcv([1_700_000_000_000, 10, 12, 9, 11, 25])
    chart = ChartSession("abc123", "BTC/USDT", "5m", [candle], candle, "BULLISH", True)
    payload = chart.as_dict()
    assert (payload["symbol"], payload["timeframe"], payload["price"], payload["trend"]) == ("BTC/USDT", "5m", 11.0, "BULLISH")
    assert len(payload["candles"]) == 1 and payload["forming"]["t"] == candle.t


def test_higher_timeframe_mapping_and_signal_bar_idempotency() -> None:
    assert higher_timeframe("1m") == "15m"
    assert higher_timeframe("30m") == "1h"
    assert higher_timeframe("1h") == "1d"
    assert higher_timeframe("1d") == "1w"
    with pytest.raises(ValueError, match="Monthly charts"):
        higher_timeframe("1M")

    candles = [Candle(1_700_000_000_000 + index * 60_000, 100 + index, 102 + index, 99 + index, 101 + index, 10) for index in range(220)]
    chart = ChartSession("abc123", "BTC/USDT", "1m", candles=candles, higher_timeframe="1m", higher_candles=candles, higher_connected=True)
    store = SignalStore(":memory:")
    service = ChartService(feed=object(), store=store)
    try:
        first = service.evaluate_closed_bar(chart, now_ms=candles[-1].t + 60_000)
        second = service.evaluate_closed_bar(chart, now_ms=candles[-1].t + 60_000)
        assert first is second
        assert len(chart.signal_log) == 1
        assert chart.signal is first
    finally:
        store.close()


def test_server_registers_chart_management_and_backtest_routes() -> None:
    service = ChartService(feed=object(), store=SignalStore(":memory:"))
    app = create_app(service)
    paths = {(route.method, route.resource.canonical) for route in app.router.routes()}
    assert ("GET", "/api/markets") in paths
    assert ("GET", "/api/charts") in paths
    assert ("POST", "/api/charts") in paths
    assert ("DELETE", "/api/charts/{chart_id}") in paths
    assert ("POST", "/api/charts/{chart_id}/backtest") in paths
    service.store.close()


@pytest.mark.asyncio
async def test_biquote_catalog_and_ohlc_keep_forex_pair_identity_and_live_bar() -> None:
    from datetime import datetime, timezone

    class Response:
        def __init__(self, payload): self.status, self.payload = 200, payload
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): return None
        async def json(self): return self.payload

    class FakeSession:
        def __init__(self): self.calls = []
        def get(self, url, params=None):
            self.calls.append((url, params))
            if url.endswith("/api/symbols"):
                return Response([{"name": "EURUSD", "description": "Euro / US Dollar", "type": "Forex", "isActive": True}])
            current = datetime.now(timezone.utc).replace(second=0, microsecond=0)
            prior = current.timestamp() - 60
            stamp = lambda value: datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")
            return Response({"symbol": "EURUSD", "interval": params["interval"], "bars": [
                {"openTime": stamp(current.timestamp()), "open": 1.08, "high": 1.09, "low": 1.07, "close": 1.085, "volume": 0, "tickVolume": 9, "isOpen": True},
                {"openTime": stamp(prior), "open": 1.07, "high": 1.08, "low": 1.06, "close": 1.075, "volume": 0, "tickVolume": 7, "isOpen": False},
            ]})

    session = FakeSession()
    feed = BiquoteFeed(session=session)
    markets = await feed.load_markets()
    assert markets == [{"symbol": "FX:EURUSD", "base": "Euro / US Dollar", "quote": "", "display_symbol": "EUR/USD", "source": "BIQUOTE FX"}]
    closed, forming = await feed.fetch_history("FX:EURUSD", "1m", limit=500)
    assert len(closed) == 1 and closed[0].v == 7
    assert forming is not None and forming.t > closed[0].t and forming.v == 9
    assert "/api/EURUSD/ohlc" in session.calls[-1][0]

