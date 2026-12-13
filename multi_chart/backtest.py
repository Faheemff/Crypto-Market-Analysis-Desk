"""Walk-forward next-candle simulation using the live rule engine."""
from __future__ import annotations

from typing import Any

from multi_chart.data_feed import candle_close_ms
from multi_chart.signal_engine import evaluate_signal


def net_trade_result(side: str, entry: float, exit_price: float, stop: float, units: float, fee_pct_per_side: float, slippage_bps_per_side: float) -> tuple[float, float]:
    """Return net PnL and two-sided costs after adverse entry/exit slippage."""
    slip = slippage_bps_per_side / 10_000
    fee = fee_pct_per_side / 100
    if side == "BUY":
        entry_fill, exit_fill = entry * (1 + slip), exit_price * (1 - slip)
        gross = (exit_fill - entry_fill) * units
    else:
        entry_fill, exit_fill = entry * (1 - slip), exit_price * (1 + slip)
        gross = (entry_fill - exit_fill) * units
    costs = (entry_fill + exit_fill) * units * fee
    return gross - costs, costs


def run_backtest(
    candles: list[Any],
    higher_timeframe_candles: list[Any],
    *,
    timeframe: str,
    symbol: str = "",
    fee_pct_per_side: float = 0.1,
    slippage_bps_per_side: float = 5.0,
    risk_pct: float = 1.0,
    expiry_candles: int = 12,
    starting_equity: float = 10_000.0,
) -> dict[str, Any]:
    """Simulate one non-overlapping position at a time with next-bar-only fills."""
    for label, value, low, high in (
        ("fee", fee_pct_per_side, 0, 2),
        ("slippage", slippage_bps_per_side, 0, 100),
        ("risk", risk_pct, 0.1, 5),
    ):
        if not low <= value <= high:
            raise ValueError(f"{label} setting is outside its allowed range")
    if expiry_candles < 1 or expiry_candles > 100:
        raise ValueError("expiry must be between 1 and 100 candles")
    if starting_equity <= 0:
        raise ValueError("starting equity must be positive")

    equity = float(starting_equity)
    peak = equity
    max_drawdown = 0.0
    trades: list[dict[str, Any]] = []
    index = 199
    while index < len(candles) - 1:
        close_boundary = candle_close_ms(_ts(candles[index]), timeframe)
        closed_higher = [bar for bar in higher_timeframe_candles if candle_close_ms(_ts(bar), _higher_timeframe(timeframe)) <= close_boundary]
        decision = evaluate_signal(candles[:index + 1], closed_higher, timeframe=timeframe, symbol=symbol)
        if decision["side"] not in {"BUY", "SELL"} or decision["entry"] is None or decision["stop_loss"] is None or decision["take_profit"] is None:
            index += 1
            continue
        side = decision["side"]
        entry, stop, target = float(decision["entry"]), float(decision["stop_loss"]), float(decision["take_profit"])
        actual_entry = _open(candles[index + 1])
        risk_per_unit = entry - stop if side == "BUY" else stop - entry
        actual_risk = actual_entry - stop if side == "BUY" else stop - actual_entry
        actual_reward = target - actual_entry if side == "BUY" else actual_entry - target
        if actual_risk <= 0 or actual_reward <= 0 or actual_reward / actual_risk < 2.0:
            index += 1
            continue
        if risk_per_unit <= 0:
            index += 1
            continue
        risk_cash = equity * risk_pct / 100
        units = risk_cash / risk_per_unit
        outcome, exit_price, exit_index = None, None, None
        for future_index in range(index + 1, min(len(candles), index + expiry_candles + 1)):
            candle = candles[future_index]
            high, low, close = _ohlc(candle)
            open_price = _open(candle)
            stop_hit = low <= stop if side == "BUY" else high >= stop
            target_hit = high >= target if side == "BUY" else low <= target
            if stop_hit:
                outcome, exit_price, exit_index = "SL", min(open_price, stop) if side == "BUY" else max(open_price, stop), future_index
                break
            if target_hit:
                outcome, exit_price, exit_index = "TP", target, future_index
                break
            if future_index == min(len(candles) - 1, index + expiry_candles):
                outcome, exit_price, exit_index = "EXPIRED", close, future_index
                break
        if outcome is None or exit_price is None or exit_index is None:
            break
        units = risk_cash / actual_risk
        net_pnl, costs = net_trade_result(side, actual_entry, exit_price, stop, units, fee_pct_per_side, slippage_bps_per_side)
        net_r = net_pnl / risk_cash
        equity += net_pnl
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, (peak - equity) / peak * 100)
        trades.append({
            "side": side, "score": decision["score"], "entry": actual_entry, "signal_entry": entry, "stop_loss": stop,
            "take_profit": target, "rr": decision["rr"], "outcome": outcome,
            "result_r": net_r, "net_pnl": net_pnl, "costs": costs,
            "signal_at": _ts(candles[index]), "closed_at": _ts(candles[exit_index]),
        })
        index = exit_index + 1

    gains = sum(max(item["net_pnl"], 0) for item in trades)
    losses = abs(sum(min(item["net_pnl"], 0) for item in trades))
    wins = sum(item["net_pnl"] > 0 for item in trades)
    return {
        "symbol": symbol, "timeframe": timeframe, "trades": len(trades), "wins": wins,
        "win_rate": wins / len(trades) * 100 if trades else None,
        "profit_factor": gains / losses if losses else ("∞" if gains else None),
        "max_drawdown_pct": max_drawdown,
        "total_return_pct": (equity / starting_equity - 1) * 100,
        "starting_equity": starting_equity, "ending_equity": equity,
        "risk_pct": risk_pct,
        "fees_pct_per_side": fee_pct_per_side,
        "slippage_bps_per_side": slippage_bps_per_side,
        "expiry_candles": expiry_candles,
        "results": trades[-20:],
    }


def _higher_timeframe(timeframe: str) -> str:
    from multi_chart.service import higher_timeframe

    return higher_timeframe(timeframe)


def _ts(candle: Any) -> int:
    if isinstance(candle, dict):
        return int(candle["t"] if "t" in candle else candle["timestamp"])
    return int(candle.t if hasattr(candle, "t") else candle.timestamp)


def _ohlc(candle: Any) -> tuple[float, float, float]:
    if isinstance(candle, dict):
        return float(candle["h"]), float(candle["l"]), float(candle["c"])
    return float(candle.h), float(candle.l), float(candle.c)


def _open(candle: Any) -> float:
    return float(candle["o"] if isinstance(candle, dict) else candle.o)

