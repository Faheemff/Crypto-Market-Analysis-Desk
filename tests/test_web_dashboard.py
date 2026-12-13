"""Local web dashboard HTTP, WebSocket, and market-chart payload checks."""
from decimal import Decimal
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from config import load_config
from core.display import DisplayState
from core.chart_sources import ChartSourceError
from core.models import Candle, NoTrade
from core.utils import utc_now_ms
from core.web_dashboard import WebDashboard
from main import _web_market_payload


def test_dashboard_markup_uses_light_theme_and_analysis_controls() -> None:
    page_html = (Path(__file__).resolve().parents[1] / "core" / "web" / "index.html").read_text(encoding="utf-8")
    assert "Market Analysis Desk" in page_html
    assert "color-scheme: light" in page_html
    assert "#ffffff" in page_html.lower() and "#16a34a" in page_html and "#dc2626" in page_html
    assert 'data-chart-layer="zones"' in page_html
    assert 'id="pair-tabs"' in page_html and 'id="live-pressure"' in page_html
    assert "forming_candles" in page_html and "LIVE CANDLE" in page_html
    assert "number(live.o, 3)" in page_html and "number(live.v, 4)" in page_html
    assert "Intrabar buyers/sellers reading provisional" in page_html
    assert "Fibonacci" in page_html and "Bollinger bands" in page_html


def test_market_payload_contains_all_configured_closed_timeframes() -> None:
    config = load_config("config.yaml")
    candle = Candle(timestamp=1_800_000_000_000, open=100, high=102, low=99, close=101, volume=5)

    class FeedSnapshotStub:
        timeframes = ("1m", "15m", "1h")
        forming_candles = {}

        def get_candles(self, _symbol: str, _timeframe: str) -> list[Candle]:
            return [candle]

    state = DisplayState(
        symbol="BTC/USDT:USDT", mode="paper", price=Decimal("101"),
        signal=NoTrade(symbol="BTC/USDT:USDT", reasons=["outside_killzone"]),
        updated_at_ms=1_800_000_001_000, stale=False,
    )
    live_open = utc_now_ms() // 60_000 * 60_000
    FeedSnapshotStub.forming_candles = {
        ("BTC/USDT:USDT", "1m"): {"t": live_open, "o": 101.0, "h": 102.0, "l": 100.5, "c": 101.5, "v": 3.0, "live": True, "updated_at": utc_now_ms()}
    }

    payload = _web_market_payload(state, FeedSnapshotStub(), config)

    assert set(payload["candles"]) == {"1m", "15m", "1h"}
    assert payload["candles"]["1m"] == [{"t": candle.timestamp, "o": 100.0, "h": 102.0, "l": 99.0, "c": 101.0, "v": 5.0}]
    assert set(payload["timeframe_analysis"]) == {"1m", "15m", "1h"}
    assert set(payload["chart_layers"]) == {"1m", "15m", "1h"}
    assert set(payload["chart_layers"]["1m"]) >= {"ema_fast", "ema_slow", "ema_trend", "vwap", "bb_upper", "swings", "breaks", "order_blocks", "fvgs", "liquidity", "range"}
    assert payload["timeframe_analysis"]["15m"]["trend"] == "ranging"
    assert payload["strategy_timeframes"] == {"entry": "1m", "trend": "15m", "htf": "1h", "charts": ["5m", "4h", "1d"]}
    assert payload["signal"]["type"] == "no_trade"
    assert payload["signal"]["reasons"] == ["outside_killzone"]
    assert payload["forming_candles"]["1m"]["live"] is True
    assert payload["forming_candles"]["1m"]["c"] == 101.5


def test_chart_overlay_series_align_and_include_long_ema_history() -> None:
    config = load_config("config.yaml")
    candles = []
    for index in range(250):
        close = 100 + index * 0.04 + (index % 7 - 3) * 0.12
        open_price = close - (0.08 if index % 2 else -0.08)
        candles.append(Candle(
            timestamp=1_800_000_000_000 + index * 60_000,
            open=open_price, high=max(open_price, close) + 0.25,
            low=min(open_price, close) - 0.25, close=close, volume=10 + index % 5,
        ))

    class LongHistoryFeed:
        timeframes = ("1m",)

        def get_candles(self, _symbol: str, _timeframe: str) -> list[Candle]:
            return candles

    state = DisplayState(
        symbol="BTC/USDT:USDT", mode="paper", price=candles[-1].close,
        signal=NoTrade(symbol="BTC/USDT:USDT", reasons=["outside_killzone"]),
        updated_at_ms=candles[-1].timestamp + 60_000, stale=False,
    )
    payload = _web_market_payload(state, LongHistoryFeed(), config)
    layers = payload["chart_layers"]["1m"]

    assert len(payload["candles"]["1m"]) == 160
    assert len(layers["ema_fast"]) == len(layers["ema_slow"]) == len(layers["ema_trend"]) == 160
    assert layers["ema_trend"][-1] is not None
    assert len(layers["vwap"]) == len(layers["bb_upper"]) == len(layers["bb_lower"]) == 160


@pytest.mark.asyncio
async def test_local_page_and_websocket_stream_current_dashboard_state() -> None:
    dashboard = WebDashboard(port=8765)
    await dashboard.publish({"symbols": [{"symbol": "BTC/USDT:USDT", "price": "100"}], "news": []})

    async with TestClient(TestServer(dashboard.application)) as client:
        response = await client.get("/")
        assert response.status == 200
        page_html = await response.text()
        assert "Market Analysis Desk" in page_html
        assert 'id="chart-focus"' in page_html
        assert 'id="focus-title"' in page_html
        assert 'id="multi-chart-grid"' in page_html
        assert 'id="chart-add-symbol"' in page_html and 'id="chart-add-timeframe"' in page_html
        assert 'id="chart-fullscreen"' in page_html
        assert 'id="external-chart-source"' in page_html and 'id="external-chart-grid"' in page_html
        assert 'id="external-chart-symbol"' in page_html and 'value="mt5"' in page_html
        assert 'id="chart-focus-source-reset"' in page_html
        assert "drawAnnotationTags" in page_html
        assert "canvas.onwheel" in page_html and "double-click to reset" in page_html
        assert "renderMultiChartGrid" in page_html and "configured MEXC pairs" in page_html
        assert "canvas.title=detail" not in page_html
        assert 'data-page="plan"' in page_html
        assert 'id="selected-timeframe-explanation"' in page_html
        assert 'id="plan-profit"' in page_html
        assert "color-scheme: light" in page_html
        assert "#ffffff" in page_html.lower() and "#16a34a" in page_html and "#dc2626" in page_html
        assert 'data-chart-layer="zones"' in page_html
        assert "Fibonacci" in page_html and "Bollinger bands" in page_html

        async with client.ws_connect("/ws") as socket:
            initial = await socket.receive_json()
            assert initial["symbols"][0]["price"] == "100"
            await dashboard.publish({"symbols": [{"symbol": "BTC/USDT:USDT", "price": "101"}], "news": []})
            updated = await socket.receive_json()
            assert updated["symbols"][0]["price"] == "101"


@pytest.mark.asyncio
async def test_extra_chart_catalog_and_candle_routes_are_read_only() -> None:
    class StubChartSources:
        async def catalog(self, source: str) -> dict:
            return {"source": source, "source_label": "Binance USDⓈ-M Futures", "count": 1, "markets": [{"symbol": "BTCUSDT", "label": "BTC/USDT · PERPETUAL"}]}

        async def candles(self, source: str, symbol: str, timeframe: str, limit: int) -> dict:
            return {"source": source, "symbol": symbol, "timeframe": timeframe, "limit": limit, "candles": [], "forming_candle": None}

        async def close(self) -> None:
            return None

    dashboard = WebDashboard(chart_sources=StubChartSources())
    async with TestClient(TestServer(dashboard.application)) as client:
        catalog = await (await client.get("/api/charts/catalog?source=binance-usdm")).json()
        candles_response = await client.get("/api/charts/candles?source=binance-usdm&symbol=BTCUSDT&timeframe=1m&limit=500")
        candles = await candles_response.json()

    assert catalog["markets"][0]["symbol"] == "BTCUSDT"
    assert candles_response.status == 200
    assert candles["symbol"] == "BTCUSDT" and candles["timeframe"] == "1m"
