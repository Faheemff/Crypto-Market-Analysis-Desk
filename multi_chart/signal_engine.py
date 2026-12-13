"""Explainable directional setup scoring for confirmed and provisional candle scans."""
from __future__ import annotations

from typing import Any

from multi_chart.data_feed import Candle, candle_close_ms
from multi_chart.indicators import calculate_indicators
from multi_chart.structure import analyze_structure


WEIGHTS = {
    "local_trend": 15,
    "higher_timeframe": 15,
    "structure_break": 15,
    "order_block_retest": 15,
    "fvg_confluence": 10,
    "liquidity_sweep": 10,
    "premium_discount": 10,
    "momentum": 5,
    "volume": 5,
}
assert sum(WEIGHTS.values()) == 100


def trade_plan(side: str, entry: float, stop_loss: float, take_profit: float, min_rr: float = 2.0) -> dict[str, float] | None:
    """Validate side-specific price ordering and minimum reward-to-risk."""
    if side == "BUY":
        risk, reward = entry - stop_loss, take_profit - entry
    elif side == "SELL":
        risk, reward = stop_loss - entry, entry - take_profit
    else:
        return None
    if risk <= 0 or reward <= 0:
        return None
    rr = reward / risk
    if rr < min_rr:
        return None
    return {"entry": float(entry), "stop_loss": float(stop_loss), "take_profit": float(take_profit), "rr": float(rr)}


def market_trend(candles: list[Any]) -> str:
    """Classify a timeframe only when its 20/50/200 EMA stack is ready."""
    if len(candles) < 200:
        return "RANGE"
    values = calculate_indicators(candles)
    close = _field(candles[-1], "c", "close")
    ema20, ema50, ema200 = (values[key][-1] for key in ("ema20", "ema50", "ema200"))
    if None in (ema20, ema50, ema200):
        return "RANGE"
    if close > ema20 > ema50 > ema200:
        return "BULLISH"
    if close < ema20 < ema50 < ema200:
        return "BEARISH"
    return "RANGE"


def evaluate_signal(
    candles: list[Any],
    higher_timeframe_candles: list[Any],
    *,
    timeframe: str,
    symbol: str = "",
    min_score: int = 70,
    min_rr: float = 2.0,
) -> dict[str, Any]:
    """Score the last supplied bar; callers choose and label closed vs forming-candle use."""
    if not candles:
        return _wait(None, 0, ["Waiting for closed candles", "No entry, stop or target yet"], "RANGE", "RANGE")
    local_trend = market_trend(candles)
    higher_trend = market_trend(higher_timeframe_candles)
    timestamp = int(_field(candles[-1], "t", "timestamp"))
    closed_at = candle_close_ms(timestamp, timeframe)
    if len(candles) < 200 or len(higher_timeframe_candles) < 200:
        return _wait(timestamp, 0, ["EMA200 needs 200 closed bars", "Higher-timeframe EMA200 is not ready"], local_trend, higher_trend, closed_at)

    indicators = calculate_indicators(candles)
    structure = analyze_structure(candles, indicators["atr14"])
    current = candles[-1]
    entry = _field(current, "c", "close")
    atr_now = indicators["atr14"][-1] or 0.0
    if atr_now <= 0:
        return _wait(timestamp, 0, ["ATR is not ready", "No safe stop distance yet"], local_trend, higher_trend, closed_at)
    results = [
        _candidate("BUY", candles, indicators, structure, local_trend, higher_trend, entry, atr_now, min_rr),
        _candidate("SELL", candles, indicators, structure, local_trend, higher_trend, entry, atr_now, min_rr),
    ]
    selected = max(results, key=lambda item: item["score"])
    score = selected["score"]
    can_trade = (
        score >= min_score
        and local_trend == selected["side_trend"]
        and higher_trend == selected["side_trend"]
        and selected["plan"] is not None
    )
    if can_trade:
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "side": selected["side"],
            "score": score,
            "entry": selected["plan"]["entry"],
            "stop_loss": selected["plan"]["stop_loss"],
            "take_profit": selected["plan"]["take_profit"],
            "rr": selected["plan"]["rr"],
            "reasons": selected["reasons"][:4],
            "candle_ts": timestamp,
            "next_candle_at": closed_at,
            "trend": local_trend,
            "higher_trend": higher_trend,
            "factor_scores": selected["factor_scores"],
        }
    reasons = list(selected["blockers"])
    if score < min_score:
        reasons.append(f"Setup score {score}/100 is below {min_score}")
    if local_trend != selected["side_trend"]:
        reasons.append(f"Entry trend is {local_trend.lower()}, not {selected['side_trend'].lower()}")
    if higher_trend != selected["side_trend"]:
        reasons.append(f"Higher timeframe is {higher_trend.lower()}, not aligned")
    if not reasons:
        reasons.append("A required setup or risk check did not pass")
    return _wait(timestamp, score, reasons[:4], local_trend, higher_trend, closed_at, symbol, timeframe, selected["factor_scores"])


def _candidate(side: str, candles: list[Any], indicators: dict[str, list[float | None]], structure: dict[str, Any], local_trend: str, higher_trend: str, entry: float, atr_now: float, min_rr: float) -> dict[str, Any]:
    side_trend = "BULLISH" if side == "BUY" else "BEARISH"
    same = lambda value: value == side
    latest_break = next((item for item in reversed(structure["breaks"]) if same(item["side"])), None)
    ob = next((item for item in reversed(structure["order_blocks"]) if same(item["side"]) and item["status"] in {"tested", "fresh"}), None)
    tested_ob = ob is not None and ob["status"] == "tested"
    fvg = next((item for item in reversed(structure["fvgs"]) if same(item["side"]) and item["status"] == "tested"), None)
    sweep = next((item for item in reversed(structure["sweeps"]) if same(item["side"])), None)
    dealing_range = structure["range"]
    location = bool(dealing_range and (entry < dealing_range["equilibrium"] if side == "BUY" else entry > dealing_range["equilibrium"]))

    rsi_values, macd_hist = indicators["rsi14"], indicators["macd_hist"]
    rsi_now, rsi_before = rsi_values[-1], rsi_values[-2]
    hist_now, hist_before = macd_hist[-1], macd_hist[-2]
    momentum = (
        (rsi_now is not None and rsi_before is not None and (rsi_now > rsi_before if side == "BUY" else rsi_now < rsi_before))
        or (hist_now is not None and hist_before is not None and (hist_now > hist_before if side == "BUY" else hist_now < hist_before))
    )
    volume_average = indicators["volume_sma20"][-1]
    volume_ok = volume_average is not None and _field(candles[-1], "v", "volume") > volume_average
    factors = {
        "local_trend": local_trend == side_trend,
        "higher_timeframe": higher_trend == side_trend,
        "structure_break": latest_break is not None,
        "order_block_retest": tested_ob,
        "fvg_confluence": fvg is not None,
        "liquidity_sweep": sweep is not None,
        "premium_discount": location,
        "momentum": bool(momentum),
        "volume": bool(volume_ok),
    }
    factor_scores = {name: weight if factors[name] else 0 for name, weight in WEIGHTS.items()}
    score = sum(factor_scores.values())

    anchors = []
    if ob:
        anchors.append(ob["low"] if side == "BUY" else ob["high"])
    if sweep:
        anchors.append(sweep["wick"])
    stop = (min(anchors) - 0.1 * atr_now) if side == "BUY" and anchors else (max(anchors) + 0.1 * atr_now if anchors else None)
    targets = []
    target_kind = "high" if side == "BUY" else "low"
    for swing in structure["swings"]:
        if swing["kind"] == target_kind and (swing["price"] > entry if side == "BUY" else swing["price"] < entry):
            targets.append(swing["price"])
    for pool in structure["liquidity"]:
        if pool["kind"] == target_kind and (pool["level"] > entry if side == "BUY" else pool["level"] < entry):
            targets.append(pool["level"])
    target = min(targets) if side == "BUY" and targets else max(targets) if targets else None
    plan = trade_plan(side, entry, stop, target, min_rr) if stop is not None and target is not None else None

    labels = {
        "local_trend": f"{side_trend.title()} EMA trend",
        "higher_timeframe": "Higher timeframe agrees",
        "structure_break": f"{latest_break['kind']} to the {side.lower()} side" if latest_break else "",
        "order_block_retest": "Order block retest",
        "fvg_confluence": "FVG retest",
        "liquidity_sweep": "Liquidity sweep of lows" if side == "BUY" else "Liquidity sweep of highs",
        "premium_discount": "Price in discount zone" if side == "BUY" else "Price in premium zone",
        "momentum": "RSI / MACD momentum turning",
        "volume": "Volume above its average",
    }
    reasons = [labels[name] for name in sorted(WEIGHTS, key=lambda name: WEIGHTS[name], reverse=True) if factors[name] and labels[name]][:4]
    blockers = []
    if not factors["structure_break"]:
        blockers.append("No confirmed BOS/CHoCH for this side")
    if not tested_ob and not fvg:
        blockers.append("No order-block or FVG retest")
    if not factors["premium_discount"]:
        blockers.append("Price is not in the required premium/discount zone")
    if not anchors:
        blockers.append("No OB or sweep wick for a protected stop")
    if target is None:
        blockers.append("No next confirmed liquidity target")
    elif plan is None:
        blockers.append(f"Risk/reward is below 1:{min_rr:g}")
    return {"side": side, "side_trend": side_trend, "score": score, "plan": plan, "reasons": reasons, "blockers": blockers, "factor_scores": factor_scores}


def _wait(timestamp: int | None, score: int, reasons: list[str], trend: str, higher_trend: str, next_candle_at: int | None = None, symbol: str = "", timeframe: str = "", factor_scores: dict[str, int] | None = None) -> dict[str, Any]:
    return {
        "symbol": symbol, "timeframe": timeframe, "side": "WAIT", "score": score,
        "entry": None, "stop_loss": None, "take_profit": None, "rr": None,
        "reasons": list(dict.fromkeys(reasons))[:4], "candle_ts": timestamp,
        "next_candle_at": next_candle_at, "trend": trend, "higher_trend": higher_trend,
        "factor_scores": factor_scores or {},
    }


def _field(candle: Any, short: str, long: str) -> float:
    if isinstance(candle, dict):
        return float(candle[short] if short in candle else candle[long])
    return float(getattr(candle, short, getattr(candle, long, None)))

