"""Paginated OHLCV download, gap reporting, and cache round-trip."""
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from backtest.data_loader import DataLoader
from core.models import Candle


class FakeHistoryExchange:
    def __init__(self) -> None:
        self.calls: list[tuple[int | None, int | None]] = []

    async def load_markets(self):
        return {"BTC/USDT:USDT": {}}

    async def fetch_ohlcv(self, symbol, timeframe, since=None, limit=None):
        self.calls.append((since, limit))
        if since == 0:
            return [[0, 10, 11, 9, 10, 1], [60_000, 11, 12, 10, 11, 2]]
        if since == 120_000:
            return [[180_000, 13, 14, 12, 13, 3]]
        return []


@pytest.mark.asyncio
async def test_loader_paginates_reports_gaps_and_reuses_cache() -> None:
    cache_dir = Path(__file__).parent / f".loader_{uuid4().hex}"
    exchange = FakeHistoryExchange()
    loader = DataLoader(exchange, cache_dir)
    try:
        candles = await loader.download_ohlcv("BTC/USDT:USDT", "1m", 0, 240_000, limit=2)
        assert [item.timestamp for item in candles] == [0, 60_000, 180_000]
        gaps = loader.detect_gaps(candles, "1m")
        assert len(gaps) == 1 and gaps[0].missing_candles == 1
        assert len(exchange.calls) == 2
        cached = await loader.download_ohlcv("BTC/USDT:USDT", "1m", 0, 240_000, limit=2)
        assert cached == candles and len(exchange.calls) == 2
        assert DataLoader.load_csv(loader.cache_path("BTC/USDT:USDT", "1m", 0, 240_000)) == candles
    finally:
        if cache_dir.exists():
            for file in cache_dir.iterdir():
                file.unlink()
            cache_dir.rmdir()


def test_gap_detector_returns_empty_for_contiguous_data() -> None:
    candles = [Candle(timestamp=i * 60_000, open=Decimal(10), high=Decimal(11), low=Decimal(9), close=Decimal(10), volume=Decimal(1)) for i in range(3)]
    assert DataLoader.detect_gaps(candles, "1m") == []
