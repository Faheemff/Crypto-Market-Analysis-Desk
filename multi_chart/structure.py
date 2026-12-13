"""Confirmed swing, break, order-block, FVG and liquidity analysis."""
from __future__ import annotations

from typing import Any


def _field(candle: Any, short: str, long: str) -> float:
    if isinstance(candle, dict):
        return float(candle[short] if short in candle else candle[long])
    return float(getattr(candle, short, getattr(candle, long, None)))


def confirmed_swings(candles: list[Any], radius: int = 5) -> list[dict[str, Any]]:
    """Return pivots only when all `radius` candles on their right are closed."""
    if radius < 1:
        raise ValueError("swing confirmation radius must be positive")
    found: list[dict[str, Any]] = []
    for index in range(radius, len(candles) - radius):
        left, right = index - radius, index + radius + 1
        highs = [_field(candles[position], "h", "high") for position in range(left, right)]
        lows = [_field(candles[position], "l", "low") for position in range(left, right)]
        pivot_high = _field(candles[index], "h", "high")
        pivot_low = _field(candles[index], "l", "low")
        if pivot_high == max(highs) and highs.count(pivot_high) == 1:
            found.append({"index": index, "confirmed_at": index + radius, "kind": "high", "price": pivot_high})
        if pivot_low == min(lows) and lows.count(pivot_low) == 1:
            found.append({"index": index, "confirmed_at": index + radius, "kind": "low", "price": pivot_low})
    return sorted(found, key=lambda item: (item["index"], item["kind"]))


def analyze_structure(candles: list[Any], atr_values: list[float | None] | None = None, radius: int = 5) -> dict[str, Any]:
    """Analyze only the supplied closed candles; no right-side data is accessed."""
    if not candles:
        return {"trend": "RANGE", "swings": [], "breaks": [], "order_blocks": [], "fvgs": [], "liquidity": [], "sweeps": [], "support": None, "resistance": None, "range": None}
    swings = confirmed_swings(candles, radius)
    breaks: list[dict[str, Any]] = []
    trend = "RANGE"
    for current_index in range(1, len(candles)):
        eligible = [item for item in swings if item["confirmed_at"] <= current_index]
        close = _field(candles[current_index], "c", "close")
        previous_close = _field(candles[current_index - 1], "c", "close")
        high_swing = next((item for item in reversed(eligible) if item["kind"] == "high"), None)
        low_swing = next((item for item in reversed(eligible) if item["kind"] == "low"), None)
        if high_swing and close > high_swing["price"] and previous_close <= high_swing["price"]:
            kind = "CHoCH" if trend == "BEARISH" else "BOS"
            breaks.append({"index": current_index, "level": high_swing["price"], "side": "BUY", "kind": kind})
            trend = "BULLISH"
        elif low_swing and close < low_swing["price"] and previous_close >= low_swing["price"]:
            kind = "CHoCH" if trend == "BULLISH" else "BOS"
            breaks.append({"index": current_index, "level": low_swing["price"], "side": "SELL", "kind": kind})
            trend = "BEARISH"

    latest_high = next((item for item in reversed(swings) if item["kind"] == "high"), None)
    latest_low = next((item for item in reversed(swings) if item["kind"] == "low"), None)
    atr = next((float(value) for value in reversed(atr_values or []) if value is not None), 0.0)
    tolerance = max(atr * 0.1, _field(candles[-1], "c", "close") * 0.0002)
    liquidity = _liquidity_pools(swings, tolerance)
    sweeps = _sweeps(candles[-1], liquidity)
    order_blocks = _order_blocks(candles, breaks)
    fvgs = _fvg_zones(candles, atr_values)
    swing_low = latest_low["price"] if latest_low else None
    swing_high = latest_high["price"] if latest_high else None
    dealing_range = None
    if swing_low is not None and swing_high is not None and swing_high > swing_low:
        dealing_range = {"low": swing_low, "high": swing_high, "equilibrium": (swing_low + swing_high) / 2}
    return {
        "trend": trend, "swings": swings[-32:], "breaks": breaks[-12:],
        "order_blocks": order_blocks[-8:], "fvgs": fvgs[-12:], "liquidity": liquidity[-16:],
        "sweeps": sweeps, "support": swing_low, "resistance": swing_high, "range": dealing_range,
    }


def _liquidity_pools(swings: list[dict[str, Any]], tolerance: float) -> list[dict[str, Any]]:
    pools: list[dict[str, Any]] = []
    for kind in ("high", "low"):
        selected = [item for item in swings if item["kind"] == kind]
        clusters: list[list[dict[str, Any]]] = []
        for swing in selected:
            cluster = next((group for group in clusters if abs(swing["price"] - sum(x["price"] for x in group) / len(group)) <= tolerance), None)
            if cluster is None:
                clusters.append([swing])
            else:
                cluster.append(swing)
        for cluster in clusters:
            if len(cluster) >= 2:
                pools.append({
                    "kind": kind, "level": sum(item["price"] for item in cluster) / len(cluster),
                    "members": [item["index"] for item in cluster],
                    "confirmed_at": max(item["confirmed_at"] for item in cluster),
                })
    return pools


def _sweeps(last: Any, pools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    high, low, close = (_field(last, key, long) for key, long in (("h", "high"), ("l", "low"), ("c", "close")))
    result = []
    for pool in pools:
        level = pool["level"]
        if pool["kind"] == "high" and high > level and close < level:
            result.append({"side": "SELL", "level": level, "wick": high, "kind": "high"})
        if pool["kind"] == "low" and low < level and close > level:
            result.append({"side": "BUY", "level": level, "wick": low, "kind": "low"})
    return result


def _order_blocks(candles: list[Any], breaks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for event in breaks[-8:]:
        side, break_index = event["side"], event["index"]
        for source in range(break_index - 1, max(-1, break_index - 13), -1):
            opened = _field(candles[source], "o", "open")
            closed = _field(candles[source], "c", "close")
            if (side == "BUY" and closed < opened) or (side == "SELL" and closed > opened):
                low = _field(candles[source], "l", "low")
                high = _field(candles[source], "h", "high")
                touches = [index for index in range(break_index + 1, len(candles)) if _overlap(candles[index], low, high)]
                status = "tested" if touches and touches[-1] == len(candles) - 1 else "mitigated" if touches else "fresh"
                result.append({"side": side, "start": source, "break_index": break_index, "low": low, "high": high, "status": status})
                break
    return result


def _fvg_zones(candles: list[Any], atr_values: list[float | None] | None) -> list[dict[str, Any]]:
    result = []
    for index in range(2, len(candles)):
        left_high = _field(candles[index - 2], "h", "high")
        left_low = _field(candles[index - 2], "l", "low")
        current_high = _field(candles[index], "h", "high")
        current_low = _field(candles[index], "l", "low")
        if current_low > left_high:
            side, low, high = "BUY", left_high, current_low
        elif current_high < left_low:
            side, low, high = "SELL", current_high, left_low
        else:
            continue
        atr = float(atr_values[index]) if atr_values and index < len(atr_values) and atr_values[index] is not None else 0.0
        if atr and high - low < atr * 0.2:
            continue
        touched = [position for position in range(index + 1, len(candles)) if _overlap(candles[position], low, high)]
        filled = any((_field(candles[position], "l", "low") <= low if side == "BUY" else _field(candles[position], "h", "high") >= high) for position in touched)
        status = "filled" if filled else "tested" if touched and touched[-1] == len(candles) - 1 else "mitigated" if touched else "fresh"
        result.append({"side": side, "start": index, "low": low, "high": high, "status": status})
    return result


def _overlap(candle: Any, low: float, high: float) -> bool:
    return _field(candle, "l", "low") <= high and _field(candle, "h", "high") >= low

