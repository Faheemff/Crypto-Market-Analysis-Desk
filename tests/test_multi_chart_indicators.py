"""Hand-checked closed-candle indicator and structure behavior."""
from __future__ import annotations

from multi_chart.data_feed import Candle
from multi_chart.indicators import atr, bollinger, calculate_indicators, ema, macd, rsi, sma
from multi_chart.structure import analyze_structure, confirmed_swings


def test_ema_sma_seed_and_recursive_update() -> None:
    assert ema([1, 2, 3, 4], 3) == [None, None, 2.0, 3.0]
    assert sma([1, 2, 3, 4], 3) == [None, None, 2.0, 3.0]


def test_rsi_flat_and_rising_edges() -> None:
    flat = rsi([5.0] * 16, 14)
    rising = rsi([float(value) for value in range(16)], 14)
    assert flat[14:] == [50.0, 50.0]
    assert rising[14:] == [100.0, 100.0]


def test_atr_and_bollinger_hand_calculation() -> None:
    assert atr([10, 12], [8, 9], [9, 11], 2) == [None, 2.5]
    middle, upper, lower = bollinger([1, 2, 3], 3, 2)
    assert middle[-1] == 2
    assert abs((upper[-1] - middle[-1]) - 2 * (2 / 3) ** 0.5) < 1e-12
    assert abs((middle[-1] - lower[-1]) - (upper[-1] - middle[-1])) < 1e-12


def test_macd_series_align_and_warmup() -> None:
    line, signal, histogram = macd([float(value) for value in range(40)], 3, 5, 2)
    assert all(value is None for value in line[:4])
    assert line[4] is not None
    assert all(value is None for value in signal[:5])
    assert signal[5] is not None
    assert abs(histogram[-1] - (line[-1] - signal[-1])) < 1e-12


def test_indicator_bundle_contains_expected_series() -> None:
    candles = [Candle(index * 60_000, 100 + index, 102 + index, 99 + index, 101 + index, 10 + index) for index in range(220)]
    values = calculate_indicators(candles)
    assert set(values) == {"ema20", "ema50", "ema200", "rsi14", "macd", "macd_signal", "macd_hist", "atr14", "bb_mid", "bb_upper", "bb_lower", "volume_sma20"}
    assert len(values["ema200"]) == len(candles) and values["ema200"][-1] is not None


def test_swing_requires_five_closed_bars_on_its_right() -> None:
    candles = []
    for index in range(10):
        high = 20 if index == 5 else 12 + (index % 3)
        low = 8 + (index % 2)
        close = 10.0
        candles.append(Candle(index, close, high, low, close, 1))
    assert not any(item["index"] == 5 for item in confirmed_swings(candles, radius=5))
    candles.append(Candle(10, 10, 12, 8, 10, 1))
    swing = next(item for item in confirmed_swings(candles, radius=5) if item["index"] == 5)
    assert swing == {"index": 5, "confirmed_at": 10, "kind": "high", "price": 20.0}


def test_structure_output_never_reads_forming_candle() -> None:
    candles = [Candle(index, 10, 12, 8, 10, 1) for index in range(8)]
    result = analyze_structure(candles, radius=2)
    assert result["swings"] == []
    assert result["trend"] == "RANGE"

