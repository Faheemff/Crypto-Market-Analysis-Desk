"""Hand-calculated indicator regression checks."""
import numpy as np

from core.indicators import atr, bollinger, ema, macd, rsi, stochastic, vwap


def test_ema_sma_seed_and_recurrence() -> None:
    np.testing.assert_allclose(ema([1, 2, 3, 4, 5], 3), [np.nan, np.nan, 2, 3, 4], equal_nan=True)


def test_rsi_wilder_and_flat_price_edge() -> None:
    np.testing.assert_allclose(rsi([1, 2, 3, 2, 3], 2), [np.nan, np.nan, 100, 50, 75], equal_nan=True)
    np.testing.assert_allclose(rsi([4, 4, 4, 4], 2), [np.nan, np.nan, 100, 100], equal_nan=True)


def test_atr_true_range_and_wilder_smoothing() -> None:
    actual = atr([10, 12, 13, 12], [8, 9, 11, 10], [9, 11, 12, 11], 2)
    np.testing.assert_allclose(actual, [np.nan, 2.5, 2.25, 2.125], equal_nan=True)


def test_macd_and_bollinger_hand_values() -> None:
    line, signal, hist = macd([1, 2, 3, 4, 5], 1, 2, 2)
    np.testing.assert_allclose(line, [np.nan, 0.5, 0.5, 0.5, 0.5], equal_nan=True)
    np.testing.assert_allclose(signal, [np.nan, np.nan, 0.5, 0.5, 0.5], equal_nan=True)
    np.testing.assert_allclose(hist, [np.nan, np.nan, 0, 0, 0], equal_nan=True)
    mid, upper, lower = bollinger([1, 2, 3], 3, 2)
    np.testing.assert_allclose([mid[-1], upper[-1], lower[-1]], [2, 3.6329931619, 0.3670068381])


def test_vwap_resets_on_utc_midnight() -> None:
    actual = vwap([2, 3, 4], [2, 3, 4], [2, 3, 4], [1, 1, 2], [86_399_000, 86_400_000, 86_401_000])
    np.testing.assert_allclose(actual, [2, 3, 11 / 3])


def test_stochastic_warmup_flat_range_and_short_input() -> None:
    k, d = stochastic([3, 3, 3, 4], [1, 1, 1, 2], [2, 2, 2, 3], 2, 2, 2)
    np.testing.assert_allclose(k, [np.nan, np.nan, 50, 58.3333333333], equal_nan=True)
    np.testing.assert_allclose(d, [np.nan, np.nan, np.nan, 54.1666666667], equal_nan=True)
    assert np.isnan(ema([1], 3)).all()
    flat_k, flat_d = stochastic([2, 2], [2, 2], [2, 2], 1, 1, 1)
    np.testing.assert_allclose(flat_k, [0, 0])
    np.testing.assert_allclose(flat_d, [0, 0])
