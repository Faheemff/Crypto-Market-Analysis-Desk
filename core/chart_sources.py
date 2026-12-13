"""Read-only Binance and logged-in MetaTrader chart data for the web dashboard."""
from __future__ import annotations

import asyncio
import importlib
import threading
import time
from datetime import datetime, timezone
from typing import Any

import aiohttp


class ChartSourceError(RuntimeError):
    """An actionable error returned by a chart market-data source."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


BINANCE_SOURCES = {
    "binance-spot": {
        "label": "Binance Spot",
        "exchange_info": "https://data-api.binance.vision/api/v3/exchangeInfo",
        "klines": "https://data-api.binance.vision/api/v3/klines",
    },
    "binance-usdm": {
        "label": "Binance USDⓈ-M Futures",
        "exchange_info": "https://fapi.binance.com/fapi/v1/exchangeInfo",
        "klines": "https://fapi.binance.com/fapi/v1/klines",
    },
    "binance-coinm": {
        "label": "Binance COIN-M Futures",
        "exchange_info": "https://dapi.binance.com/dapi/v1/exchangeInfo",
        "klines": "https://dapi.binance.com/dapi/v1/klines",
    },
}

BINANCE_TIMEFRAMES = frozenset({"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M"})
MT5_TIMEFRAMES = {
    "1m": "TIMEFRAME_M1", "3m": "TIMEFRAME_M3", "5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15",
    "30m": "TIMEFRAME_M30", "1h": "TIMEFRAME_H1", "2h": "TIMEFRAME_H2", "4h": "TIMEFRAME_H4",
    "6h": "TIMEFRAME_H6", "8h": "TIMEFRAME_H8", "12h": "TIMEFRAME_H12", "1d": "TIMEFRAME_D1",
    "1w": "TIMEFRAME_W1", "1M": "TIMEFRAME_MN1",
}

# Pair names from CentralCharts' Forex alphabetical list. The page title says 128,
# while its current five result pages contain 136 unique pair rows.
CENTRALCHARTS_FOREX_PAIRS = tuple("""
AUD/CAD AUD/CHF AUD/CNH AUD/CZK AUD/DKK AUD/HKD AUD/HUF AUD/JPY AUD/MXN AUD/NOK AUD/NZD AUD/PLN AUD/SEK AUD/SGD AUD/USD AUD/ZAR
CAD/CHF CAD/CNH CAD/CZK CAD/DKK CAD/HKD CAD/HUF CAD/JPY CAD/MXN CAD/NOK CAD/PLN CAD/SEK CAD/SGD CAD/ZAR
CHF/CNH CHF/CZK CHF/DKK CHF/HKD CHF/HUF CHF/JPY CHF/MXN CHF/NOK CHF/PLN CHF/SEK CHF/SGD CHF/TRY CHF/ZAR
DKK/CZK DKK/HKD DKK/HUF DKK/MXN DKK/NOK DKK/PLN DKK/SEK DKK/SGD DKK/ZAR
EUR/AUD EUR/CAD EUR/CHF EUR/CNH EUR/CZK EUR/DKK EUR/GBP EUR/HKD EUR/HUF EUR/ILS EUR/JPY EUR/MXN EUR/NOK EUR/NZD EUR/PLN EUR/SEK EUR/SGD EUR/TRY EUR/USD EUR/ZAR
GBP/AUD GBP/CAD GBP/CHF GBP/CNH GBP/CZK GBP/DKK GBP/HKD GBP/HUF GBP/JPY GBP/MXN GBP/NOK GBP/NZD GBP/PLN GBP/SEK GBP/SGD GBP/USD GBP/ZAR
JPY/CZK JPY/DKK JPY/HKD JPY/HUF JPY/MXN JPY/NOK JPY/PLN JPY/SEK JPY/SGD JPY/ZAR
NOK/CZK NOK/HKD NOK/HUF NOK/MXN NOK/PLN NOK/SEK NOK/SGD NOK/ZAR
NZD/CAD NZD/CHF NZD/CZK NZD/DKK NZD/HKD NZD/HUF NZD/JPY NZD/MXN NZD/NOK NZD/PLN NZD/SEK NZD/SGD NZD/USD NZD/ZAR
USD/CAD USD/CHF USD/CNH USD/CZK USD/DKK USD/HKD USD/HUF USD/ILS USD/JPY USD/MXN USD/NOK USD/PLN USD/SEK USD/SGD USD/TRY USD/ZAR
""".split())


def _timeframe_end_ms(open_ms: int, timeframe: str) -> int:
    if timeframe == "1M":
        current = datetime.fromtimestamp(open_ms / 1000, tz=timezone.utc)
        if current.month == 12:
            next_open = datetime(current.year + 1, 1, 1, tzinfo=timezone.utc)
        else:
            next_open = datetime(current.year, current.month + 1, 1, tzinfo=timezone.utc)
        return int(next_open.timestamp() * 1000)
    amount, unit = int(timeframe[:-1]), timeframe[-1]
    units = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
    if unit not in units:
        raise ChartSourceError(f"Unsupported chart timeframe: {timeframe}", 400)
    return open_ms + amount * units[unit]


def split_candles(rows: list[Any], timeframe: str, now_ms: int | None = None) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Normalize exchange/MT5 rates and keep a forming bar separate from closed bars."""
    current_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    closed: list[dict[str, Any]] = []
    forming: dict[str, Any] | None = None
    for row in rows:
        try:
            if isinstance(row, dict):
                timestamp = int(row.get("time", row.get("t"))) * (1000 if int(row.get("time", 0)) < 10_000_000_000 else 1)
                opened, high, low, close = (float(row[key]) for key in ("open", "high", "low", "close"))
                volume = float(row.get("tick_volume", row.get("real_volume", row.get("volume", 0))) or 0)
                close_ms = _timeframe_end_ms(timestamp, timeframe)
            elif getattr(getattr(row, "dtype", None), "names", None):
                timestamp = int(row["time"]) * 1000
                opened, high, low, close = (float(row[key]) for key in ("open", "high", "low", "close"))
                volume = float(row["tick_volume"])
                close_ms = _timeframe_end_ms(timestamp, timeframe)
            else:
                timestamp = int(row[0])
                if timestamp < 10_000_000_000:
                    timestamp *= 1000
                opened, high, low, close, volume = (float(row[index]) for index in (1, 2, 3, 4, 5))
                close_ms = int(row[6]) + 1 if len(row) > 6 and int(row[6]) > timestamp else _timeframe_end_ms(timestamp, timeframe)
        except (IndexError, KeyError, TypeError, ValueError, OverflowError):
            continue
        candle = {"t": timestamp, "o": opened, "h": high, "l": low, "c": close, "v": volume}
        if close_ms > current_ms:
            candle.update({"live": True, "updated_at": current_ms})
            forming = candle
        else:
            closed.append(candle)
    return closed[-500:], forming


class ChartSources:
    """Fetch exchange catalog/history and read rates from an already logged-in MT5 terminal."""

    def __init__(self, *, request_timeout_sec: float = 12.0, catalog_ttl_sec: int = 300) -> None:
        self.request_timeout_sec = request_timeout_sec
        self.catalog_ttl_sec = catalog_ttl_sec
        self._catalogs: dict[str, tuple[float, list[dict[str, str]]]] = {}
        self._catalog_lock = asyncio.Lock()
        self._mt5_lock = threading.RLock()
        self._mt5_module: Any = None
        self._mt5_initialized = False
        self._mt5_symbols: dict[str, dict[str, str]] = {}

    async def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        timeout = aiohttp.ClientTimeout(total=self.request_timeout_sec)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, params=params) as response:
                    if response.status == 429:
                        raise ChartSourceError("Binance rate limit reached; wait briefly and retry.", 429)
                    response.raise_for_status()
                    return await response.json()
        except ChartSourceError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise ChartSourceError(f"Chart data request failed: {type(exc).__name__}") from exc

    async def catalog(self, source: str, *, force: bool = False) -> dict[str, Any]:
        if source == "mt5":
            try:
                broker_markets = await asyncio.to_thread(self._mt5_catalog)
            except ChartSourceError as exc:
                markets = self._with_forex_reference_pairs([])
                return {
                    "source": source, "source_label": "MT5 broker", "markets": markets,
                    "count": len(markets), "broker_symbol_count": 0,
                    "forex_pair_count": len(CENTRALCHARTS_FOREX_PAIRS), "matched_forex_pair_count": 0,
                    "broker_connected": False, "broker_error": str(exc),
                }
            markets = self._with_forex_reference_pairs(broker_markets)
            return {
                "source": source, "source_label": "MT5 broker", "markets": markets,
                "count": len(markets), "broker_symbol_count": len(broker_markets),
                "forex_pair_count": len(CENTRALCHARTS_FOREX_PAIRS),
                "matched_forex_pair_count": sum(bool(item.get("available")) for item in markets if item.get("is_forex_reference_pair")),
                "broker_connected": True,
            }
        if source not in BINANCE_SOURCES:
            raise ChartSourceError("Choose Binance Spot, USDⓈ-M, COIN-M, or MT5 charts.", 400)
        cached = None if force else self._catalogs.get(source)
        if cached and cached[0] > time.monotonic():
            markets = cached[1]
        else:
            async with self._catalog_lock:
                cached = None if force else self._catalogs.get(source)
                if cached and cached[0] > time.monotonic():
                    markets = cached[1]
                else:
                    markets = await self._binance_catalog(source)
                    self._catalogs[source] = (time.monotonic() + self.catalog_ttl_sec, markets)
        return {"source": source, "source_label": BINANCE_SOURCES[source]["label"], "markets": markets, "count": len(markets)}

    async def _binance_catalog(self, source: str) -> list[dict[str, str]]:
        info = await self._get_json(BINANCE_SOURCES[source]["exchange_info"])
        markets: list[dict[str, str]] = []
        for item in info.get("symbols", []) if isinstance(info, dict) else []:
            status = item.get("status", item.get("contractStatus"))
            if status != "TRADING":
                continue
            if source == "binance-usdm" and item.get("quoteAsset") not in {"USDT", "USDC"}:
                continue
            if source == "binance-coinm" and item.get("contractType") not in {"PERPETUAL", "CURRENT_QUARTER", "NEXT_QUARTER"}:
                continue
            symbol = str(item.get("symbol") or "")
            if not symbol:
                continue
            base, quote = str(item.get("baseAsset") or ""), str(item.get("quoteAsset") or "")
            kind = str(item.get("contractType") or ("SPOT" if source == "binance-spot" else ""))
            markets.append({"symbol": symbol, "label": f"{base}/{quote}" + (f" · {kind}" if kind and kind != "SPOT" else ""), "base": base, "quote": quote})
        return sorted(markets, key=lambda market: (market["base"], market["quote"], market["symbol"]))

    def _mt5(self) -> Any:
        if self._mt5_module is None:
            try:
                self._mt5_module = importlib.import_module("MetaTrader5")
            except ImportError as exc:
                raise ChartSourceError("MT5 charts need the MetaTrader5 package, an installed MT5 desktop terminal, and a broker account logged in there.", 503) from exc
        if not self._mt5_initialized:
            if not self._mt5_module.initialize():
                error = self._mt5_module.last_error()
                raise ChartSourceError(f"MT5 terminal is unavailable or not logged in ({error}). Open the broker's MT5 desktop and retry.", 503)
            self._mt5_initialized = True
        return self._mt5_module

    def _mt5_catalog(self) -> list[dict[str, str]]:
        with self._mt5_lock:
            mt5 = self._mt5()
            symbols = mt5.symbols_get()
            if symbols is None:
                raise ChartSourceError(f"MT5 could not read broker symbols ({mt5.last_error()}).", 503)
            result: list[dict[str, str]] = []
            self._mt5_symbols.clear()
            for item in symbols:
                name = str(getattr(item, "name", "") or "")
                if not name:
                    continue
                path = str(getattr(item, "path", "") or "")
                self._mt5_symbols[name] = {"symbol": name, "label": f"{name} · {path}" if path else name, "base": str(getattr(item, "currency_base", "") or ""), "quote": str(getattr(item, "currency_profit", "") or ""), "path": path}
                result.append(self._mt5_symbols[name])
            return sorted(result, key=lambda market: market["symbol"])

    @staticmethod
    def _with_forex_reference_pairs(broker_markets: list[dict[str, str]]) -> list[dict[str, Any]]:
        """Add the CentralCharts forex universe while retaining exact broker symbols."""
        by_currency_pair: dict[tuple[str, str], str] = {}
        for market in broker_markets:
            base, quote = str(market.get("base") or "").upper(), str(market.get("quote") or "").upper()
            if base and quote:
                by_currency_pair[(base, quote)] = str(market["symbol"])

        # Some MT5 servers omit the currency metadata. Match common broker suffixes
        # such as EURUSD.a or EURUSDm by their leading six-letter ISO code.
        for pair in CENTRALCHARTS_FOREX_PAIRS:
            base, quote = pair.split("/")
            key = (base, quote)
            if key in by_currency_pair:
                continue
            code = base + quote
            for market in broker_markets:
                symbol = str(market.get("symbol") or "")
                compact = "".join(char for char in symbol.upper() if char.isalnum())
                if compact == code or (compact.startswith(code) and len(compact) <= len(code) + 8):
                    by_currency_pair[key] = symbol
                    break

        result: list[dict[str, Any]] = list(broker_markets)
        existing = {str(market.get("symbol") or "").upper(): market for market in result}
        for pair in CENTRALCHARTS_FOREX_PAIRS:
            base, quote = pair.split("/")
            broker_symbol = by_currency_pair.get((base, quote), "")
            alias = {
                "symbol": pair,
                "label": f"{pair} · MT5 {broker_symbol}" if broker_symbol else f"{pair} · not offered by this MT5 broker",
                "base": base,
                "quote": quote,
                "is_forex_reference_pair": True,
                "available": bool(broker_symbol),
                "broker_symbol": broker_symbol,
            }
            existing_symbol = existing.get(pair.upper())
            if existing_symbol is not None:
                existing_symbol.update(alias)
            else:
                result.append(alias)
        return sorted(result, key=lambda market: (str(market.get("base") or ""), str(market.get("quote") or ""), str(market.get("symbol") or "")))

    async def candles(self, source: str, symbol: str, timeframe: str, limit: int = 500) -> dict[str, Any]:
        if not symbol or len(symbol) > 64:
            raise ChartSourceError("Choose a valid chart symbol.", 400)
        if not 1 <= limit <= 500:
            raise ChartSourceError("Chart history limit must be between 1 and 500 candles.", 400)
        if source == "mt5":
            if timeframe not in MT5_TIMEFRAMES:
                raise ChartSourceError(f"MT5 does not support the {timeframe} chart interval.", 400)
            candles, forming = await asyncio.to_thread(self._mt5_candles, symbol, timeframe, limit)
            return {"source": source, "source_label": "MT5 broker", "symbol": symbol, "timeframe": timeframe, "candles": candles, "forming_candle": forming}
        if source not in BINANCE_SOURCES:
            raise ChartSourceError("Unknown chart source.", 400)
        if timeframe not in BINANCE_TIMEFRAMES:
            raise ChartSourceError(f"Binance does not support the {timeframe} chart interval.", 400)
        catalog = await self.catalog(source)
        known = {item["symbol"] for item in catalog["markets"]}
        if symbol not in known:
            raise ChartSourceError("That symbol is not currently tradable in the selected Binance market.", 404)
        rows = await self._get_json(BINANCE_SOURCES[source]["klines"], {"symbol": symbol, "interval": timeframe, "limit": limit})
        if not isinstance(rows, list):
            raise ChartSourceError("The exchange returned an invalid candle response.")
        candles, forming = split_candles(rows, timeframe)
        return {"source": source, "source_label": BINANCE_SOURCES[source]["label"], "symbol": symbol, "timeframe": timeframe, "candles": candles, "forming_candle": forming}

    def _mt5_candles(self, symbol: str, timeframe: str, limit: int) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        with self._mt5_lock:
            mt5 = self._mt5()
            if symbol not in self._mt5_symbols:
                self._mt5_catalog()
            if symbol not in self._mt5_symbols or not mt5.symbol_select(symbol, True):
                raise ChartSourceError(f"MT5 broker symbol is unavailable: {symbol}.", 404)
            period = getattr(mt5, MT5_TIMEFRAMES[timeframe], None)
            if period is None:
                raise ChartSourceError(f"MT5 terminal does not expose the {timeframe} interval.", 400)
            rows = mt5.copy_rates_from_pos(symbol, period, 0, limit)
            if rows is None:
                raise ChartSourceError(f"MT5 could not load {symbol} candles ({mt5.last_error()}).", 502)
            return split_candles(list(rows), timeframe)

    async def close(self) -> None:
        def shutdown() -> None:
            with self._mt5_lock:
                if self._mt5_initialized and self._mt5_module is not None:
                    self._mt5_module.shutdown()
                self._mt5_initialized = False
        await asyncio.to_thread(shutdown)
