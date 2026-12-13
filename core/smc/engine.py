"""Closed-candle SMC setup scoring and explicit no-trade decisions."""
from __future__ import annotations

from decimal import Decimal
from math import isfinite

import numpy as np

from config import AppConfig
from core.indicators import atr, ema, macd, rsi
from core.microstructure import MicrostructureMetrics, combine_metrics, direction_agrees
from core.models import Candle, NoTrade, Side, Signal
from core.smc.fvg import FvgZone, find_fvgs
from core.smc.liquidity import LiquidityPool, LiquiditySweep, detect_sweeps, find_liquidity_pools
from core.smc.order_blocks import OrderBlock, find_order_blocks
from core.smc.structure import BreakKind, StructureSnapshot, Trend, analyze_structure
from core.smc.zones import in_killzone, range_position
from core.utils import utc_now_ms


class SMCEngine:
    """Evaluate the same explicit SMC rules for paper, live, and replay candles."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def evaluate(
        self,
        symbol: str,
        candles: list[Candle],
        trend_candles: list[Candle],
        htf_candles: list[Candle],
        order_book: dict[str, object] | None,
        trades: list[dict[str, object]],
        *,
        created_at: int | None = None,
    ) -> Signal | NoTrade:
        """Build one signal or an explicit rejection from closed entry/HTF inputs."""
        now = created_at if created_at is not None else utc_now_ms()
        required = max(self.config.indicators.ema_trend, self.config.indicators.atr, self.config.indicators.rsi, self.config.indicators.macd[1] + self.config.indicators.macd[2]) + 1
        if len(candles) < required:
            return NoTrade(symbol=symbol, reasons=["indicators_not_ready"] , created_at=now)
        if not candles or not trend_candles or not htf_candles:
            return NoTrade(symbol=symbol, reasons=["timeframe_data_not_ready"], created_at=now)
        for name, sequence in (("entry", candles), ("trend", trend_candles), ("htf", htf_candles)):
            if any(not candle.closed for candle in sequence):
                return NoTrade(symbol=symbol, reasons=[f"{name}_contains_open_candle"], created_at=now)
        if any(candles[i].timestamp >= candles[i + 1].timestamp for i in range(len(candles) - 1)):
            return NoTrade(symbol=symbol, reasons=["entry_candles_not_strictly_chronological"], created_at=now)

        highs = np.asarray([float(item.high) for item in candles], dtype=float)
        lows = np.asarray([float(item.low) for item in candles], dtype=float)
        closes = np.asarray([float(item.close) for item in candles], dtype=float)
        atr_values = atr(highs, lows, closes, self.config.indicators.atr)
        rsi_values = rsi(closes, self.config.indicators.rsi)
        fast = ema(closes, self.config.indicators.ema_fast)
        slow = ema(closes, self.config.indicators.ema_slow)
        trend_ema = ema(closes, self.config.indicators.ema_trend)
        macd_line, macd_signal, _ = macd(closes, *self.config.indicators.macd)
        last = len(candles) - 1
        latest_values = (atr_values[last], rsi_values[last], fast[last], slow[last], trend_ema[last], macd_line[last], macd_signal[last])
        if not all(isfinite(float(value)) for value in latest_values):
            return NoTrade(symbol=symbol, reasons=["indicators_not_ready"], created_at=now)

        structure = analyze_structure(candles, self.config.smc.swing_lookback)
        trend_structure = analyze_structure(trend_candles, self.config.smc.swing_lookback)
        htf_structure = analyze_structure(htf_candles, self.config.smc.swing_lookback)
        latest_break = structure.breaks[-1] if structure.breaks else None
        direction: Side | None
        if latest_break is not None and latest_break.kind == BreakKind.CHOCH:
            direction = latest_break.side
        elif structure.trend == Trend.BULLISH:
            direction = Side.LONG
        elif structure.trend == Trend.BEARISH:
            direction = Side.SHORT
        elif latest_break is not None:
            direction = latest_break.side
        else:
            return NoTrade(symbol=symbol, reasons=["entry_structure_ranging"], created_at=now)

        reject_reasons: list[str] = []
        if direction == Side.LONG:
            if trend_structure.trend == Trend.BEARISH:
                reject_reasons.append("trend_timeframe_bearish")
            if htf_structure.trend == Trend.BEARISH:
                reject_reasons.append("htf_bearish")
        else:
            if trend_structure.trend == Trend.BULLISH:
                reject_reasons.append("trend_timeframe_bullish")
            if htf_structure.trend == Trend.BULLISH:
                reject_reasons.append("htf_bullish")
        current_price = closes[last]
        location = range_position(current_price, structure)
        if location is None:
            reject_reasons.append("confirmed_range_unavailable")
        elif direction == Side.LONG and not location.discount:
            reject_reasons.append("long_not_in_discount")
        elif direction == Side.SHORT and not location.premium:
            reject_reasons.append("short_not_in_premium")

        closed_at = candles[last].timestamp + self._entry_timeframe_ms()
        killzone_ok = in_killzone(closed_at, self.config.smc.killzones_utc, enabled=self.config.smc.killzones_enabled)
        if not killzone_ok:
            reject_reasons.append("outside_killzone")

        book_trades: list[dict[str, object]] = trades
        micro = combine_metrics(order_book, book_trades, depth_levels=self.config.microstructure.ob_depth_levels, cvd_window_sec=self.config.microstructure.cvd_window_sec, now_ms=now)
        micro_ok, micro_reason = direction_agrees(
            micro,
            direction,
            obi_threshold=Decimal(str(self.config.microstructure.obi_threshold)),
            max_spread_bps=Decimal(str(self.config.microstructure.max_spread_bps)),
        )
        if not micro_ok and micro_reason:
            reject_reasons.append(micro_reason)

        entry_swings = list(structure.swings)
        pools = find_liquidity_pools(entry_swings, atr_values.tolist(), swing_lookback=self.config.smc.swing_lookback)
        sweeps = detect_sweeps(candles, pools)
        latest_sweep = next((item for item in reversed(sweeps) if item.side == direction), None)
        blocks = find_order_blocks(candles, structure.breaks, atr_values.tolist(), max_age_candles=self.config.smc.ob_max_age_candles, displacement_atr=self.config.smc.displacement_atr)
        fvgs = find_fvgs(candles, atr_values.tolist(), min_size_atr=self.config.smc.fvg_min_size_atr)
        current_candle = candles[last]
        eligible_blocks = [item for item in blocks if item.side == direction and item.tradable and self._touches(current_candle, item.low, item.high)]
        eligible_fvgs = [item for item in fvgs if item.side == direction and item.tradable and item.first_retest_index is not None and self._touches(current_candle, item.low, item.high)]
        candidates: list[tuple[int, str, float, float, bool]] = []
        candidates.extend((item.created_at_index, "order_block", item.low, item.high, item.status.value == "tested") for item in eligible_blocks)
        candidates.extend((item.created_index, "fvg", item.low, item.high, True) for item in eligible_fvgs)
        if not candidates:
            reject_reasons.append("no_retested_fresh_zone")

        if reject_reasons:
            return NoTrade(symbol=symbol, reasons=list(dict.fromkeys(reject_reasons)), created_at=now)

        _, zone_kind, zone_low, zone_high, zone_tested = max(candidates, key=lambda item: item[0])
        entry = (Decimal(str(zone_low)) + Decimal(str(zone_high))) / Decimal("2")
        current_atr = Decimal(str(float(atr_values[last])))
        buffer = current_atr * Decimal("0.1")
        if latest_sweep is not None and last - latest_sweep.index <= 5:
            stop_anchor = min(zone_low, latest_sweep.wick_extreme) if direction == Side.LONG else max(zone_high, latest_sweep.wick_extreme)
        else:
            stop_anchor = zone_low if direction == Side.LONG else zone_high
        stop = Decimal(str(stop_anchor)) - buffer if direction == Side.LONG else Decimal(str(stop_anchor)) + buffer
        target = self._target(direction, float(entry), structure, pools)
        if target is None:
            return NoTrade(symbol=symbol, reasons=["opposing_liquidity_target_unavailable"], created_at=now)
        take_profit = Decimal(str(target))
        if direction == Side.LONG and (stop >= entry or take_profit <= entry):
            return NoTrade(symbol=symbol, reasons=["invalid_long_protection_geometry"], created_at=now)
        if direction == Side.SHORT and (stop <= entry or take_profit >= entry):
            return NoTrade(symbol=symbol, reasons=["invalid_short_protection_geometry"], created_at=now)
        rr = abs(take_profit - entry) / abs(entry - stop)
        if rr < Decimal(str(self.config.smc.min_rr)):
            return NoTrade(symbol=symbol, reasons=["rr_below_minimum"], created_at=now)

        momentum_ok = self._momentum_agrees(direction, current_price, rsi_values[last], fast[last], slow[last], trend_ema[last], macd_line[last], macd_signal[last])
        recent_break = latest_break is not None and latest_break.side == direction and last - latest_break.index <= 10
        other_fvg_confluence = any(item.side == direction and item.tradable and self._overlaps(item.low, item.high, zone_low, zone_high) for item in fvgs)
        alignment = direction == Side.LONG and trend_structure.trend == Trend.BULLISH and htf_structure.trend == Trend.BULLISH or direction == Side.SHORT and trend_structure.trend == Trend.BEARISH and htf_structure.trend == Trend.BEARISH
        weights = self.config.smc.weights.model_dump()
        components = {
            "htf_alignment": self._weighted(weights["htf_alignment"], 1.0 if alignment else 0.5),
            "structure_break": self._weighted(weights["structure_break"], 1.0 if recent_break else 0.5),
            "zone_quality": self._weighted(weights["zone_quality"], 1.0 if zone_kind == "order_block" and zone_tested else 0.75),
            "fvg_confluence": self._weighted(weights["fvg_confluence"], 1.0 if zone_kind == "fvg" or other_fvg_confluence else 0.0),
            "sweep_present": self._weighted(weights["sweep_present"], 1.0 if latest_sweep is not None and last - latest_sweep.index <= 5 else 0.0),
            "premium_discount": weights["premium_discount"],
            "killzone": weights["killzone"] if killzone_ok else 0,
            "momentum": weights["momentum"] if momentum_ok else 0,
            "microstructure": weights["microstructure"] if micro_ok else 0,
        }
        score = min(100, max(0, sum(components.values())))
        if score < self.config.smc.score_threshold:
            return NoTrade(symbol=symbol, reasons=["score_below_threshold"], created_at=now)
        reasons = [f"{direction.value}_bias", "price_in_discount" if direction == Side.LONG else "price_in_premium", f"retested_{zone_kind}"]
        if recent_break:
            reasons.append(f"recent_{latest_break.kind.value}")
        if latest_sweep is not None and last - latest_sweep.index <= 5:
            reasons.append("recent_liquidity_sweep")
        if not alignment:
            reasons.append("ranging_higher_timeframe_score_penalty")
        return Signal(symbol=symbol, side=direction, entry=entry, stop_loss=stop, take_profit=take_profit, rr=rr, score=score, components=components, reasons=reasons, created_at=now)

    def _entry_timeframe_ms(self) -> int:
        """Convert the configured entry timeframe without exchange-side assumptions."""
        from core.data_feed import timeframe_milliseconds

        return timeframe_milliseconds(self.config.timeframes.entry)

    @staticmethod
    def _touches(candle: Candle, low: float, high: float) -> bool:
        """Return whether a candle wick intersects an inclusive zone interval."""
        return float(candle.low) <= high and float(candle.high) >= low

    @staticmethod
    def _overlaps(low_a: float, high_a: float, low_b: float, high_b: float) -> bool:
        """Return whether two price intervals overlap."""
        return low_a <= high_b and low_b <= high_a

    @staticmethod
    def _weighted(weight: int, ratio: float) -> int:
        """Convert one factor ratio to whole points without exceeding its weight."""
        return max(0, min(weight, round(weight * ratio)))

    @staticmethod
    def _momentum_agrees(side: Side, price: float, rsi_value: float, fast: float, slow: float, trend: float, macd_line: float, macd_signal: float) -> bool:
        """Require RSI, EMA ordering, trend EMA, and MACD to agree with direction."""
        if side == Side.LONG:
            return rsi_value >= 50 and fast > slow and price > trend and macd_line > macd_signal
        return rsi_value <= 50 and fast < slow and price < trend and macd_line < macd_signal

    @staticmethod
    def _target(side: Side, entry: float, structure: StructureSnapshot, pools: list[LiquidityPool]) -> float | None:
        """Choose the nearest opposing confirmed swing or equal-liquidity pool."""
        if side == Side.LONG:
            candidates = [pool.level for pool in pools if pool.kind == "high" and pool.level > entry]
            if structure.latest_high is not None and structure.latest_high.price > entry:
                candidates.append(structure.latest_high.price)
            return min(candidates) if candidates else None
        candidates = [pool.level for pool in pools if pool.kind == "low" and pool.level < entry]
        if structure.latest_low is not None and structure.latest_low.price < entry:
            candidates.append(structure.latest_low.price)
        return max(candidates) if candidates else None
