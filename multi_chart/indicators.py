"""Small, deterministic technical indicators over completed OHLCV candles."""
from __future__ import annotations

from math import sqrt
from typing import Any


def _number(value: Any) -> float:
    return float(value)


def _ema_non_null(values: list[float], period: int) -> list[float | None]:
    result: list[float | None] = [None] * len(values)
    if period < 1 or len(values) < period:
        return result
    current = sum(values[:period]) / period
    result[period - 1] = current
    alpha = 2 / (period + 1)
    for index in range(period, len(values)):
        current += alpha * (values[index] - current)
        result[index] = current
    return result


def ema(values: list[float], period: int) -> list[float | None]:
    """SMA-seeded EMA; entries stay None until a full seed window exists."""
    return _ema_non_null([_number(value) for value in values], period)


def sma(values: list[float], period: int) -> list[float | None]:
    """Trailing simple moving average with aligned warm-up values."""
    if period < 1:
        raise ValueError("SMA period must be positive")
    numbers = [_number(value) for value in values]
    result: list[float | None] = [None] * len(numbers)
    rolling = 0.0
    for index, value in enumerate(numbers):
        rolling += value
        if index >= period:
            rolling -= numbers[index - period]
        if index >= period - 1:
            result[index] = rolling / period
    return result


def rsi(closes: list[float], period: int = 14) -> list[float | None]:
    """Wilder RSI using only current and prior values."""
    values = [_number(value) for value in closes]
    result: list[float | None] = [None] * len(values)
    if period < 1 or len(values) <= period:
        return result
    gains = [max(values[index] - values[index - 1], 0.0) for index in range(1, len(values))]
    losses = [max(values[index - 1] - values[index], 0.0) for index in range(1, len(values))]
    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period

    def reading(gain: float, loss: float) -> float:
        if gain == 0 and loss == 0:
            return 50.0
        if loss == 0:
            return 100.0
        return 100 - 100 / (1 + gain / loss)

    result[period] = reading(average_gain, average_loss)
    for index in range(period + 1, len(values)):
        delta_index = index - 1
        average_gain = (average_gain * (period - 1) + gains[delta_index]) / period
        average_loss = (average_loss * (period - 1) + losses[delta_index]) / period
        result[index] = reading(average_gain, average_loss)
    return result


def atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> list[float | None]:
    """Wilder average true range, seeded from the first `period` true ranges."""
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("high, low and close arrays must have equal lengths")
    high_values, low_values, close_values = map(lambda seq: [_number(value) for value in seq], (highs, lows, closes))
    result: list[float | None] = [None] * len(close_values)
    if period < 1 or len(close_values) < period:
        return result
    ranges = []
    for index, (high, low) in enumerate(zip(high_values, low_values, strict=True)):
        previous_close = close_values[index - 1] if index else close_values[index]
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    current = sum(ranges[:period]) / period
    result[period - 1] = current
    for index in range(period, len(ranges)):
        current = (current * (period - 1) + ranges[index]) / period
        result[index] = current
    return result


def macd(closes: list[float], fast: int = 12, slow: int = 26, signal_period: int = 9) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """MACD line, signal line and histogram with aligned warm-up gaps."""
    values = [_number(value) for value in closes]
    fast_line, slow_line = ema(values, fast), ema(values, slow)
    line: list[float | None] = [None] * len(values)
    indices: list[int] = []
    compact: list[float] = []
    for index, (fast_value, slow_value) in enumerate(zip(fast_line, slow_line, strict=True)):
        if fast_value is not None and slow_value is not None:
            indices.append(index)
            compact.append(fast_value - slow_value)
            line[index] = fast_value - slow_value
    compact_signal = _ema_non_null(compact, signal_period)
    signal: list[float | None] = [None] * len(values)
    for index, value in zip(indices, compact_signal, strict=True):
        signal[index] = value
    histogram = [None if a is None or b is None else a - b for a, b in zip(line, signal, strict=True)]
    return line, signal, histogram


def bollinger(closes: list[float], period: int = 20, deviations: float = 2.0) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """SMA and population-standard-deviation Bollinger Bands."""
    values = [_number(value) for value in closes]
    middle: list[float | None] = [None] * len(values)
    upper: list[float | None] = [None] * len(values)
    lower: list[float | None] = [None] * len(values)
    if period < 1:
        raise ValueError("Bollinger period must be positive")
    for end in range(period - 1, len(values)):
        window = values[end - period + 1:end + 1]
        average = sum(window) / period
        width = sqrt(sum((value - average) ** 2 for value in window) / period) * deviations
        middle[end], upper[end], lower[end] = average, average + width, average - width
    return middle, upper, lower


def calculate_indicators(candles: list[Any]) -> dict[str, list[float | None]]:
    """Compute the configured indicator series once for a closed candle window."""
    closes = [float(_field(candle, "c", "close")) for candle in candles]
    highs = [float(_field(candle, "h", "high")) for candle in candles]
    lows = [float(_field(candle, "l", "low")) for candle in candles]
    volumes = [float(_field(candle, "v", "volume")) for candle in candles]
    macd_line, macd_signal, macd_hist = macd(closes)
    bb_mid, bb_upper, bb_lower = bollinger(closes)
    return {
        "ema20": ema(closes, 20), "ema50": ema(closes, 50), "ema200": ema(closes, 200),
        "rsi14": rsi(closes, 14), "macd": macd_line, "macd_signal": macd_signal,
        "macd_hist": macd_hist, "atr14": atr(highs, lows, closes, 14),
        "bb_mid": bb_mid, "bb_upper": bb_upper, "bb_lower": bb_lower,
        "volume_sma20": sma(volumes, 20),
    }


def _field(candle: Any, short: str, long: str) -> Any:
    if isinstance(candle, dict):
        return candle[short] if short in candle else candle[long]
    return getattr(candle, short, getattr(candle, long, None))

