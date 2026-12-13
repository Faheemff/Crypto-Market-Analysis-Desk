"""Read-only exchange chart catalog and candle normalization checks."""
from __future__ import annotations

import numpy as np
import pytest

from core.chart_sources import CENTRALCHARTS_FOREX_PAIRS, ChartSourceError, ChartSources, split_candles


def test_split_binance_rows_keeps_forming_bar_separate() -> None:
    now = 1_800_000_060_000
    rows = [
        [now - 60_000, "100", "103", "99", "102", "4", now - 1, "400", 1, "2", "200", "0"],
        [now, "102", "104", "101", "103", "5", now + 59_999, "500", 2, "3", "300", "0"],
    ]

    closed, forming = split_candles(rows, "1m", now)

    assert closed == [{"t": now - 60_000, "o": 100.0, "h": 103.0, "l": 99.0, "c": 102.0, "v": 4.0}]
    assert forming == {"t": now, "o": 102.0, "h": 104.0, "l": 101.0, "c": 103.0, "v": 5.0, "live": True, "updated_at": now}


def test_split_mt5_numpy_rates_converts_seconds_and_marks_current_bar_live() -> None:
    now = 1_800_000_060_000
    rates = np.array(
        [(now // 1000, 100.0, 104.0, 99.0, 103.0, 12, 5, 0.0)],
        dtype=[("time", "i8"), ("open", "f8"), ("high", "f8"), ("low", "f8"), ("close", "f8"), ("tick_volume", "i8"), ("spread", "i8"), ("real_volume", "f8")],
    )

    closed, forming = split_candles(list(rates), "1m", now)

    assert closed == []
    assert forming == {"t": now, "o": 100.0, "h": 104.0, "l": 99.0, "c": 103.0, "v": 12.0, "live": True, "updated_at": now}


@pytest.mark.asyncio
async def test_binance_catalog_filters_active_symbols_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    source = ChartSources()
    calls = 0

    async def fake_get_json(url: str, _params=None):
        nonlocal calls
        calls += 1
        assert url.endswith("/fapi/v1/exchangeInfo")
        return {"symbols": [
            {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING", "contractType": "PERPETUAL"},
            {"symbol": "OLDUSDT", "baseAsset": "OLD", "quoteAsset": "USDT", "status": "BREAK", "contractType": "PERPETUAL"},
            {"symbol": "BTCUSD", "baseAsset": "BTC", "quoteAsset": "USD", "status": "TRADING", "contractType": "PERPETUAL"},
        ]}

    monkeypatch.setattr(source, "_get_json", fake_get_json)

    catalog = await source.catalog("binance-usdm")
    again = await source.catalog("binance-usdm")
    refreshed = await source.catalog("binance-usdm", force=True)

    assert catalog["count"] == 1
    assert catalog["markets"][0]["symbol"] == "BTCUSDT"
    assert again == catalog
    assert refreshed == catalog
    assert calls == 2


@pytest.mark.asyncio
async def test_candle_request_rejects_unlisted_symbol_before_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    source = ChartSources()

    async def fake_get_json(url: str, _params=None):
        assert url.endswith("/fapi/v1/exchangeInfo")
        return {"symbols": [{"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING", "contractType": "PERPETUAL"}]}

    monkeypatch.setattr(source, "_get_json", fake_get_json)

    with pytest.raises(ChartSourceError, match="not currently tradable") as error:
        await source.candles("binance-usdm", "FAKEUSDT", "1m")
    assert error.value.status == 404


def test_mt5_provider_reports_terminal_setup_when_package_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    source = ChartSources()

    def missing_module(_name: str):
        raise ImportError("MetaTrader5 package is not installed")

    monkeypatch.setattr("core.chart_sources.importlib.import_module", missing_module)

    with pytest.raises(ChartSourceError, match="MT5 charts need the MetaTrader5 package") as error:
        source._mt5_catalog()

    assert error.value.status == 503


def test_centralcharts_forex_reference_pairs_are_complete_and_unique() -> None:
    assert len(CENTRALCHARTS_FOREX_PAIRS) == 136
    assert len(set(CENTRALCHARTS_FOREX_PAIRS)) == 136
    assert {"AUD/CAD", "EUR/USD", "USD/JPY", "NZD/ZAR"}.issubset(CENTRALCHARTS_FOREX_PAIRS)


@pytest.mark.asyncio
async def test_mt5_catalog_lists_reference_pairs_and_matches_exact_broker_symbols(monkeypatch: pytest.MonkeyPatch) -> None:
    source = ChartSources()
    broker_markets = [
        {"symbol": "EURUSD.a", "label": "EURUSD.a · Forex\\Majors", "base": "EUR", "quote": "USD"},
        {"symbol": "BTCUSD", "label": "BTCUSD · Crypto", "base": "BTC", "quote": "USD"},
    ]
    monkeypatch.setattr(source, "_mt5_catalog", lambda: broker_markets)

    catalog = await source.catalog("mt5")
    euro = next(item for item in catalog["markets"] if item.get("is_forex_reference_pair") and item["symbol"] == "EUR/USD")
    exotic = next(item for item in catalog["markets"] if item.get("is_forex_reference_pair") and item["symbol"] == "AUD/CZK")

    assert catalog["broker_connected"] is True
    assert catalog["forex_pair_count"] == 136
    assert catalog["matched_forex_pair_count"] == 1
    assert euro["available"] is True and euro["broker_symbol"] == "EURUSD.a"
    assert exotic["available"] is False and exotic["broker_symbol"] == ""
    assert "BTCUSD" in {item["symbol"] for item in catalog["markets"]}


@pytest.mark.asyncio
async def test_mt5_catalog_keeps_forex_reference_search_available_while_terminal_is_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    source = ChartSources()

    def disconnected():
        raise ChartSourceError("Open and sign in to the broker MT5 desktop.", 503)

    monkeypatch.setattr(source, "_mt5_catalog", disconnected)

    catalog = await source.catalog("mt5")

    assert catalog["broker_connected"] is False
    assert catalog["broker_error"] == "Open and sign in to the broker MT5 desktop."
    assert catalog["forex_pair_count"] == 136
    assert len([item for item in catalog["markets"] if item.get("is_forex_reference_pair")]) == 136
    assert not any(item["available"] for item in catalog["markets"] if item.get("is_forex_reference_pair"))
