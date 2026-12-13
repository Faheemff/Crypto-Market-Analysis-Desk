"""Numpy indicator implementations with explicit warm-up NaNs."""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np


def _array(values: Sequence[float] | np.ndarray) -> np.ndarray:
    return np.asarray(values, dtype=float)


def ema(values: Sequence[float] | np.ndarray, period: int) -> np.ndarray:
    """EMA using alpha=2/(period+1), seeded by the SMA of the first period."""
    data = _array(values)
    if period < 1:
        raise ValueError("period must be positive")
    out = np.full(data.shape, np.nan, dtype=float)
    if len(data) < period:
        return out
    alpha = 2 / (period + 1)
    for end in range(period - 1, len(data)):
        if end == period - 1:
            if np.isfinite(data[:period]).all():
                out[end] = float(np.mean(data[:period]))
        elif np.isfinite(data[end]) and np.isfinite(out[end - 1]):
            out[end] = alpha * data[end] + (1 - alpha) * out[end - 1]
    return out


def _wilder(values: np.ndarray, period: int) -> np.ndarray:
    """Wilder smoothing seeded by a period-sized arithmetic mean."""
    out = np.full(values.shape, np.nan, dtype=float)
    if len(values) < period:
        return out
    seed = values[:period]
    if not np.isfinite(seed).all():
        return out
    out[period - 1] = float(np.mean(seed))
    for i in range(period, len(values)):
        if np.isfinite(values[i]) and np.isfinite(out[i - 1]):
            out[i] = (out[i - 1] * (period - 1) + values[i]) / period
    return out


def rsi(values: Sequence[float] | np.ndarray, period: int) -> np.ndarray:
    """Wilder RSI of close changes; zero average loss produces RSI 100."""
    close = _array(values)
    if period < 1:
        raise ValueError("period must be positive")
    out = np.full(close.shape, np.nan, dtype=float)
    if len(close) <= period:
        return out
    changes = np.diff(close)
    avg_gain = _wilder(np.maximum(changes, 0.0), period)
    avg_loss = _wilder(np.maximum(-changes, 0.0), period)
    for i in range(period, len(close)):
        gain, loss = avg_gain[i - 1], avg_loss[i - 1]
        if np.isfinite(gain) and np.isfinite(loss):
            out[i] = 100.0 if loss == 0 else 100.0 - 100.0 / (1.0 + gain / loss)
    return out


def atr(high: Sequence[float] | np.ndarray, low: Sequence[float] | np.ndarray, close: Sequence[float] | np.ndarray, period: int) -> np.ndarray:
    """Wilder ATR from max(H-L, |H-prevC|, |L-prevC|), seeding first TR with H-L."""
    highs, lows, closes = _array(high), _array(low), _array(close)
    if not (highs.shape == lows.shape == closes.shape):
        raise ValueError("high, low, and close must have equal length")
    if period < 1:
        raise ValueError("period must be positive")
    true_range = np.full(highs.shape, np.nan, dtype=float)
    if len(highs):
        true_range[0] = highs[0] - lows[0]
    if len(highs) > 1:
        true_range[1:] = np.maximum.reduce((highs[1:] - lows[1:], np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1])))
    return _wilder(true_range, period)


def macd(values: Sequence[float] | np.ndarray, fast: int, slow: int, signal: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return MACD line, EMA signal line, and histogram with EMA warm-ups."""
    if fast >= slow or signal < 1:
        raise ValueError("MACD requires fast < slow and positive signal period")
    data = _array(values)
    line = ema(data, fast) - ema(data, slow)
    signal_line = np.full(data.shape, np.nan, dtype=float)
    first = np.flatnonzero(np.isfinite(line))
    if len(first):
        start = int(first[0])
        signal_line[start:] = ema(line[start:], signal)
    return line, signal_line, line - signal_line


def bollinger(values: Sequence[float] | np.ndarray, period: int, deviations: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return middle and bands using SMA and population standard deviation (ddof=0)."""
    data = _array(values)
    if period < 1 or deviations < 0:
        raise ValueError("period must be positive and deviations non-negative")
    middle = np.full(data.shape, np.nan, dtype=float)
    upper, lower = middle.copy(), middle.copy()
    for idx in range(period - 1, len(data)):
        window = data[idx - period + 1 : idx + 1]
        if np.isfinite(window).all():
            avg = float(np.mean(window))
            width = deviations * float(np.std(window, ddof=0))
            middle[idx], upper[idx], lower[idx] = avg, avg + width, avg - width
    return middle, upper, lower


def vwap(high: Sequence[float] | np.ndarray, low: Sequence[float] | np.ndarray, close: Sequence[float] | np.ndarray, volume: Sequence[float] | np.ndarray, timestamps_ms: Sequence[int] | np.ndarray) -> np.ndarray:
    """Session VWAP from typical price, resetting on each UTC date boundary."""
    highs, lows, closes, volumes = map(_array, (high, low, close, volume))
    timestamps = np.asarray(timestamps_ms, dtype=np.int64)
    if not (highs.shape == lows.shape == closes.shape == volumes.shape == timestamps.shape):
        raise ValueError("OHLCV and timestamps must have equal length")
    out = np.full(closes.shape, np.nan, dtype=float)
    if not len(closes):
        return out
    days = timestamps // 86_400_000
    tp = (highs + lows + closes) / 3.0
    cumulative_pv = cumulative_volume = 0.0
    previous_day = int(days[0])
    for i, day_value in enumerate(days):
        day = int(day_value)
        if day != previous_day:
            cumulative_pv = cumulative_volume = 0.0
            previous_day = day
        cumulative_pv += tp[i] * volumes[i]
        cumulative_volume += volumes[i]
        if cumulative_volume > 0:
            out[i] = cumulative_pv / cumulative_volume
    return out


def stochastic(high: Sequence[float] | np.ndarray, low: Sequence[float] | np.ndarray, close: Sequence[float] | np.ndarray, k_period: int, smooth_k: int, d_period: int) -> tuple[np.ndarray, np.ndarray]:
    """Return smoothed %K and %D, where %D is an SMA of smoothed %K."""
    highs, lows, closes = _array(high), _array(low), _array(close)
    if not (highs.shape == lows.shape == closes.shape):
        raise ValueError("high, low, and close must have equal length")
    if min(k_period, smooth_k, d_period) < 1:
        raise ValueError("stochastic periods must be positive")
    raw = np.full(closes.shape, np.nan, dtype=float)
    for idx in range(k_period - 1, len(closes)):
        hh = float(np.max(highs[idx - k_period + 1 : idx + 1]))
        ll = float(np.min(lows[idx - k_period + 1 : idx + 1]))
        raw[idx] = 0.0 if hh == ll else 100.0 * (closes[idx] - ll) / (hh - ll)
    smooth = np.full(raw.shape, np.nan, dtype=float)
    for idx in range(smooth_k - 1, len(raw)):
        window = raw[idx - smooth_k + 1 : idx + 1]
        if np.isfinite(window).all():
            smooth[idx] = float(np.mean(window))
    d_line = np.full(raw.shape, np.nan, dtype=float)
    for idx in range(d_period - 1, len(raw)):
        window = smooth[idx - d_period + 1 : idx + 1]
        if np.isfinite(window).all():
            d_line[idx] = float(np.mean(window))
    return smooth, d_line
