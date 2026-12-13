"""Paginated CCXT OHLCV downloads, local CSV cache, and candle-gap reporting."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from core.data_feed import candle_from_ohlcv, timeframe_milliseconds
from core.models import Candle


@dataclass(frozen=True)
class DataGap:
    """Missing interval between two consecutive cached candle opens."""

    previous_timestamp: int
    next_timestamp: int
    missing_candles: int


class DataLoader:
    """Download market candles in pages and cache normalized OHLCV as CSV."""

    def __init__(self, exchange: Any, cache_dir: str | Path = "data") -> None:
        self.exchange = exchange
        self.cache_dir = Path(cache_dir)

    async def download_ohlcv(self, symbol: str, timeframe: str, start_ms: int, end_ms: int, *, limit: int = 1000, use_cache: bool = True) -> list[Candle]:
        """Fetch [start,end) closed candles with cursor pagination and deduplication."""
        if start_ms < 0 or end_ms <= start_ms or limit < 1:
            raise ValueError("invalid OHLCV download range or page size")
        cache_path = self.cache_path(symbol, timeframe, start_ms, end_ms)
        if use_cache and cache_path.exists():
            cached = self.load_csv(cache_path)
            if cached and cached[0].timestamp <= start_ms and cached[-1].timestamp + timeframe_milliseconds(timeframe) >= end_ms - timeframe_milliseconds(timeframe):
                return [item for item in cached if start_ms <= item.timestamp and item.timestamp + timeframe_milliseconds(timeframe) <= end_ms]
        await self.exchange.load_markets()
        frame_ms = timeframe_milliseconds(timeframe)
        cursor = start_ms
        candles: dict[int, Candle] = {}
        previous_cursor: int | None = None
        while cursor < end_ms:
            rows = await self.exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=limit)
            if not rows:
                break
            page_last = None
            for row in rows:
                timestamp = int(row[0])
                if timestamp < start_ms or timestamp + frame_ms > end_ms:
                    continue
                candle = candle_from_ohlcv(row)
                candles[timestamp] = candle
                page_last = timestamp if page_last is None else max(page_last, timestamp)
            if page_last is None:
                break
            next_cursor = page_last + frame_ms
            if previous_cursor is not None and next_cursor <= previous_cursor:
                raise RuntimeError("OHLCV pagination cursor did not advance")
            previous_cursor = cursor
            cursor = next_cursor
        result = [candles[key] for key in sorted(candles)]
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.save_csv(cache_path, result)
        return result

    def cache_path(self, symbol: str, timeframe: str, start_ms: int, end_ms: int) -> Path:
        """Return a deterministic CSV path for one symbol/timeframe/range."""
        safe_symbol = symbol.replace("/", "_").replace(":", "_")
        return self.cache_dir / f"{safe_symbol}_{timeframe}_{start_ms}_{end_ms}.csv"

    @staticmethod
    def detect_gaps(candles: list[Candle], timeframe: str) -> list[DataGap]:
        """Report missing candle intervals in a chronological OHLCV sequence."""
        frame_ms = timeframe_milliseconds(timeframe)
        sorted_candles = sorted(candles, key=lambda item: item.timestamp)
        gaps: list[DataGap] = []
        for previous, current in zip(sorted_candles, sorted_candles[1:]):
            delta = current.timestamp - previous.timestamp
            if delta > frame_ms:
                gaps.append(DataGap(previous.timestamp, current.timestamp, delta // frame_ms - 1))
        return gaps

    @staticmethod
    def load_csv(path: str | Path) -> list[Candle]:
        """Read a previously cached CSV into validated closed candles."""
        records: dict[int, Candle] = {}
        with Path(path).open("r", newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                candle = Candle(timestamp=int(row["timestamp"]), open=Decimal(row["open"]), high=Decimal(row["high"]), low=Decimal(row["low"]), close=Decimal(row["close"]), volume=Decimal(row["volume"]))
                records[candle.timestamp] = candle
        return [records[key] for key in sorted(records)]

    @staticmethod
    def save_csv(path: str | Path, candles: list[Candle]) -> None:
        """Write normalized OHLCV fields in chronological timestamp order."""
        with Path(path).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(("timestamp", "open", "high", "low", "close", "volume"))
            writer.writerows((item.timestamp, item.open, item.high, item.low, item.close, item.volume) for item in sorted(candles, key=lambda candle: candle.timestamp))
