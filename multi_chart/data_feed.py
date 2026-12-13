"""Public Binance spot OHLCV feed using the installed CCXT Pro adapter."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote


TIMEFRAME_MS: dict[str, int] = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000,
    "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000,
    "4h": 14_400_000, "6h": 21_600_000, "8h": 28_800_000,
    "12h": 43_200_000, "1d": 86_400_000, "3d": 259_200_000,
    "1w": 604_800_000, "1M": 2_592_000_000,
}


def candle_close_ms(open_ms: int, timeframe: str) -> int:
    """Return the UTC close boundary, including variable-length calendar months."""
    if timeframe not in TIMEFRAME_MS:
        raise ValueError(f"Unsupported Binance timeframe: {timeframe}")
    if timeframe != "1M":
        return open_ms + TIMEFRAME_MS[timeframe]
    opened = datetime.fromtimestamp(open_ms / 1000, tz=timezone.utc)
    year, month = (opened.year + 1, 1) if opened.month == 12 else (opened.year, opened.month + 1)
    next_month = datetime(year, month, 1, tzinfo=timezone.utc)
    return int(next_month.timestamp() * 1000)


def split_closed_candles(rows: list[list[Any]], timeframe: str, now_ms: int) -> tuple[list["Candle"], "Candle | None"]:
    """Separate confirmed bars from the one in-progress bar at a fixed clock time."""
    parsed = [Candle.from_ohlcv(row) for row in rows]
    closed = [bar for bar in parsed if candle_close_ms(bar.t, timeframe) <= now_ms]
    forming = next((bar for bar in reversed(parsed) if bar.t <= now_ms < candle_close_ms(bar.t, timeframe)), None)
    return closed[-500:], forming


@dataclass(frozen=True, slots=True)
class Candle:
    """One validated OHLCV candle; timestamp is the UTC open time in ms."""

    t: int
    o: float
    h: float
    l: float
    c: float
    v: float

    @classmethod
    def from_ohlcv(cls, row: list[Any] | tuple[Any, ...]) -> "Candle":
        if len(row) < 6:
            raise ValueError("OHLCV row requires timestamp, open, high, low, close, volume")
        candle = cls(int(row[0]), *(float(value) for value in row[1:6]))
        values = (candle.o, candle.h, candle.l, candle.c, candle.v)
        if not all(value == value and abs(value) != float("inf") for value in values):
            raise ValueError("OHLCV values must be finite")
        if candle.o <= 0 or candle.h < max(candle.o, candle.c) or candle.l > min(candle.o, candle.c) or candle.v < 0:
            raise ValueError("OHLCV candle has an invalid price range or volume")
        return candle

    def as_dict(self) -> dict[str, int | float]:
        return {"t": self.t, "o": self.o, "h": self.h, "l": self.l, "c": self.c, "v": self.v}


class BinanceFeed:
    """Small public-data wrapper around the installed CCXT Pro Binance client."""

    def __init__(self, exchange: Any | None = None) -> None:
        if exchange is None:
            import ccxt.pro as ccxtpro

            exchange = ccxtpro.binance({
                "enableRateLimit": True,
                "options": {
                    "defaultType": "spot",
                    "fetchMarkets": {"types": ["spot"]},
                    "fetchCurrencies": False,
                },
            })
        self.exchange = exchange
        self.markets: dict[str, dict[str, Any]] = {}

    async def load_markets(self) -> list[dict[str, str]]:
        loaded = await self.exchange.load_markets()
        self.markets = {
            symbol: market for symbol, market in loaded.items()
            if market.get("spot") and market.get("active") is not False
            and market.get("base") and market.get("quote")
        }
        return [{"symbol": symbol, "base": market.get("base", ""), "quote": market.get("quote", ""), "source": "BINANCE SPOT"}
                for symbol, market in sorted(self.markets.items())]

    async def fetch_history(self, symbol: str, timeframe: str, limit: int = 500) -> tuple[list[Candle], Candle | None]:
        if timeframe not in TIMEFRAME_MS:
            raise ValueError(f"Unsupported Binance timeframe: {timeframe}")
        if symbol not in self.markets:
            raise ValueError(f"Unsupported active Binance spot pair: {symbol}")
        rows = await self.exchange.fetch_ohlcv(symbol, timeframe, limit=min(500, max(100, int(limit))))
        now_ms = self.exchange.milliseconds()
        return split_closed_candles(rows, timeframe, now_ms)

    async def watch_ohlcv(self, symbol: str, timeframe: str) -> list[Candle]:
        rows = await self.exchange.watch_ohlcv(symbol, timeframe, limit=500)
        return [Candle.from_ohlcv(row) for row in rows]

    async def close(self) -> None:
        await self.exchange.close()


class BiquoteFeed:
    """Public, indicative Forex OHLC feed; each chart remains explicitly FX-prefixed."""

    BASE_URL = "https://biquote.io"
    TIMEFRAME_MAP = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "4h": "4h", "1d": "1d"}

    def __init__(self, session: Any | None = None) -> None:
        self.session = session
        self.markets: dict[str, dict[str, Any]] = {}

    async def _client(self) -> Any:
        if self.session is None:
            import aiohttp
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12))
        return self.session

    async def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        client = await self._client()
        async with client.get(f"{self.BASE_URL}{path}", params=params) as response:
            if response.status == 429:
                raise RuntimeError("Biquote Forex data is rate limited; retry after a short wait")
            if response.status >= 400:
                raise RuntimeError(f"Biquote Forex feed returned HTTP {response.status}")
            return await response.json()

    async def load_markets(self) -> list[dict[str, str]]:
        rows = await self._get("/api/symbols", {"type": "Forex", "activeOnly": "true", "quotedWithinDays": "7"})
        self.markets = {
            f"FX:{row['name']}": row for row in rows
            if row.get("type") == "Forex" and isinstance(row.get("name"), str) and row["name"]
        }
        return [
            {
                "symbol": symbol,
                "base": str(row.get("description") or row["name"]),
                "quote": "",
                "display_symbol": _fx_display_symbol(row["name"]),
                "source": "BIQUOTE FX",
            }
            for symbol, row in sorted(self.markets.items())
        ]

    async def fetch_history(self, symbol: str, timeframe: str, limit: int = 500) -> tuple[list[Candle], Candle | None]:
        interval = self.TIMEFRAME_MAP.get(timeframe)
        if interval is None:
            raise ValueError(f"Biquote Forex charts support these timeframes: {', '.join(self.TIMEFRAME_MAP)}")
        if symbol not in self.markets:
            raise ValueError(f"Choose an active Biquote Forex pair: {symbol}")
        raw_symbol = symbol.removeprefix("FX:")
        data = await self._get(f"/api/{quote(raw_symbol, safe='')}/ohlc", {"interval": interval, "limit": str(min(500, max(3, int(limit))))})
        bars = sorted(data.get("bars", []), key=lambda row: _iso_to_ms(row["openTime"]))
        parsed: list[tuple[Candle, bool]] = []
        for row in bars:
            tick_volume = row.get("tickVolume", row.get("volume", 0))
            candle = Candle.from_ohlcv([
                _iso_to_ms(row["openTime"]), row["open"], row["high"], row["low"], row["close"], tick_volume,
            ])
            parsed.append((candle, bool(row.get("isOpen", False))))
        if not parsed:
            raise RuntimeError(f"Biquote has no OHLC history for {raw_symbol}")
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        live_open = next((candle for candle, is_open in reversed(parsed) if is_open and candle_close_ms(candle.t, timeframe) > now_ms), None)
        closed = [candle for candle, _is_open in parsed if candle is not live_open and candle_close_ms(candle.t, timeframe) <= now_ms]
        return closed[-500:], live_open

    async def watch_ohlcv(self, symbol: str, timeframe: str) -> list[Candle]:
        # This adapter reads the public OHLC endpoint rather than a push stream.
        # Pace each chart/frame poll so the service loop cannot spin on fast HTTP replies.
        await asyncio.sleep(1)
        closed, forming = await self.fetch_history(symbol, timeframe, limit=3)
        if forming is None:
            raise RuntimeError("Forex market is closed or this pair has no fresh forming candle")
        return [*closed[-2:], forming]

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()
            self.session = None


def _iso_to_ms(value: str) -> int:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _fx_display_symbol(value: str) -> str:
    raw = value.split("_")[0]
    return f"{raw[:3]}/{raw[3:]}" if len(raw) == 6 else value


class CompositeFeed:
    """Route Binance crypto and public Biquote Forex by the source prefix in each chart."""

    def __init__(self, crypto: BinanceFeed | None = None, forex: BiquoteFeed | None = None) -> None:
        self.crypto = crypto or BinanceFeed()
        self.forex = forex or BiquoteFeed()
        self.source_errors: dict[str, str] = {}

    async def load_markets(self) -> list[dict[str, str]]:
        crypto_markets = await self.crypto.load_markets()
        forex_markets: list[dict[str, str]] = []
        try:
            forex_markets = await self.forex.load_markets()
            self.source_errors.pop("forex", None)
        except Exception as exc:
            self.source_errors["forex"] = type(exc).__name__
        return crypto_markets + forex_markets

    async def fetch_history(self, symbol: str, timeframe: str, limit: int = 500) -> tuple[list[Candle], Candle | None]:
        feed = self.forex if symbol.startswith("FX:") else self.crypto
        return await feed.fetch_history(symbol, timeframe, limit=limit)

    async def watch_ohlcv(self, symbol: str, timeframe: str) -> list[Candle]:
        feed = self.forex if symbol.startswith("FX:") else self.crypto
        return await feed.watch_ohlcv(symbol, timeframe)

    async def close(self) -> None:
        await asyncio.gather(self.crypto.close(), self.forex.close(), return_exceptions=True)

