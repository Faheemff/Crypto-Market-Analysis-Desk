"""The only component permitted to convert a signal into an exchange order."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from config import AppConfig
from core.models import ApprovedOrder, ExchangeMarket, OrderType, Position, Side, Signal
from core.storage import Database
from core.utils import round_down_step, round_to_tick, utc_day_key, utc_now_ms


@dataclass
class RiskState:
    """Persistent daily counters and loss controls."""

    utc_day: str
    start_equity: Decimal
    realized_pnl: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    trades_today: int = 0
    consecutive_losses: int = 0
    cooldown_until: int = 0
    halted_until: int = 0


@dataclass(frozen=True)
class RiskContext:
    """Fresh account, market, connectivity, and position state for one gate check."""

    equity: Decimal
    market: ExchangeMarket
    open_positions: list[Position]
    now_ms: int = field(default_factory=utc_now_ms)
    data_stale: bool = False
    exchange_connected: bool = True
    spread_bps: Decimal | None = None
    exchange: object | None = None
    pending_order_symbols: tuple[str, ...] = ()


@dataclass(frozen=True)
class RiskRejection:
    """One or more explicit reasons the risk gate refused a signal."""

    reasons: tuple[str, ...]


class RiskManager:
    """Apply daily loss, sizing, precision, fees, and market-state gates."""

    def __init__(self, config: AppConfig, database: Database | None = None, *, kill_switch_path: str | Path = "STOP") -> None:
        self.config = config
        self.database = database
        self.kill_switch_path = Path(kill_switch_path)
        stored = database.load_risk_state() if database is not None else None
        if stored is None:
            self.state: RiskState | None = None
        else:
            self.state = RiskState(
                utc_day=stored.utc_day,
                start_equity=Decimal(stored.start_equity),
                realized_pnl=Decimal(stored.realized_pnl),
                unrealized_pnl=Decimal(stored.unrealized_pnl),
                trades_today=stored.trades_today,
                consecutive_losses=stored.consecutive_losses,
                cooldown_until=stored.cooldown_until,
                halted_until=stored.halted_until,
            )

    async def approve(self, signal: Signal, context: RiskContext, *, order_type: OrderType = OrderType.LIMIT) -> ApprovedOrder | RiskRejection:
        """Approve one signal only after every configured hard risk gate passes."""
        reasons: list[str] = []
        if self.kill_switch_path.exists():
            reasons.append("kill_switch")
        state = self._ensure_state(context.now_ms, context.equity)
        if state.halted_until > context.now_ms:
            reasons.append("daily_loss_halt")
        elif state.halted_until:
            state.halted_until = 0
        if state.consecutive_losses >= self.config.risk.max_consecutive_losses:
            if state.cooldown_until > context.now_ms:
                reasons.append("loss_streak_cooldown")
            else:
                # A completed cooldown starts a fresh streak window.
                state.consecutive_losses = 0
                state.cooldown_until = 0
        if state.realized_pnl + state.unrealized_pnl <= -state.start_equity * Decimal(str(self.config.risk.daily_loss_limit_pct)) / Decimal("100"):
            state.halted_until = self._next_utc_day_ms(context.now_ms)
            reasons.append("daily_loss_limit")
            reasons.append("daily_loss_halt")
        positions = [position for position in context.open_positions if position.closed_at is None]
        if len(positions) + len(context.pending_order_symbols) >= self.config.risk.max_open_positions:
            reasons.append("max_open_positions")
        if any(position.symbol == signal.symbol for position in positions) or signal.symbol in context.pending_order_symbols:
            reasons.append("position_already_open_for_symbol")
        if state.trades_today >= self.config.risk.max_trades_per_day:
            reasons.append("max_trades_per_day")
        if context.data_stale:
            reasons.append("stale_data")
        if not context.exchange_connected:
            reasons.append("exchange_disconnected")
        if context.spread_bps is None:
            reasons.append("spread_unavailable")
        elif context.spread_bps > Decimal(str(self.config.microstructure.max_spread_bps)):
            reasons.append("spread_too_wide")
        if signal.rr < Decimal(str(self.config.risk.min_rr)):
            reasons.append("rr_below_minimum")
        if not self._valid_geometry(signal):
            reasons.append("invalid_stop_or_target")
        if context.equity <= 0:
            reasons.append("equity_not_positive")
        if not context.market.symbol or context.market.symbol != signal.symbol:
            reasons.append("market_symbol_mismatch")
        if reasons:
            await self._save_state()
            return RiskRejection(tuple(dict.fromkeys(reasons)))

        market = context.market
        if market.amount_step is None and context.exchange is None:
            return await self._reject_and_save(state, "amount_precision_unavailable")
        if market.price_tick is None and context.exchange is None:
            return await self._reject_and_save(state, "price_precision_unavailable")
        if market.min_amount is None or market.min_notional is None:
            return await self._reject_and_save(state, "market_limits_unavailable")
        try:
            entry = self._price_precision(signal.entry, signal.symbol, market, context.exchange)
            stop = self._price_precision(signal.stop_loss, signal.symbol, market, context.exchange)
            target = self._price_precision(signal.take_profit, signal.symbol, market, context.exchange)
        except (ArithmeticError, ValueError, TypeError) as exc:
            return await self._reject_and_save(state, f"price_precision_error:{type(exc).__name__}")
        if not self._valid_geometry_values(signal.side, entry, stop, target):
            return await self._reject_and_save(state, "invalid_precise_stop_or_target")
        stop_distance = abs(entry - stop)
        risk_amount = context.equity * Decimal(str(self.config.risk.risk_per_trade_pct)) / Decimal("100")
        cost_rate = Decimal(str(self.config.fees.taker_bps + self.config.fees.slippage_bps)) / Decimal("10000")
        risk_per_base = stop_distance + (entry + stop) * cost_rate
        if risk_per_base <= 0 or market.contract_size <= 0:
            return await self._reject_and_save(state, "invalid_risk_or_contract_size")
        base_quantity = risk_amount / risk_per_base
        max_base_by_leverage = context.equity * Decimal(self.config.exchange.leverage_cap) / entry
        base_quantity = min(base_quantity, max_base_by_leverage)
        contracts = base_quantity / market.contract_size
        try:
            contracts = self._amount_precision(contracts, signal.symbol, market, context.exchange)
        except (ArithmeticError, ValueError, TypeError) as exc:
            return await self._reject_and_save(state, f"amount_precision_error:{type(exc).__name__}")
        base_quantity = contracts * market.contract_size
        notional = base_quantity * entry
        if contracts < market.min_amount or notional < market.min_notional:
            return await self._reject_and_save(state, "size_below_min")
        max_notional = context.equity * Decimal(self.config.exchange.leverage_cap)
        if notional > max_notional:
            return await self._reject_and_save(state, "leverage_cap_exceeded")
        effective_risk = base_quantity * stop_distance + base_quantity * (entry + stop) * cost_rate
        expected_profit = base_quantity * abs(target - entry)
        estimated_cost_to_target = base_quantity * (entry + target) * cost_rate
        if expected_profit <= 0:
            return await self._reject_and_save(state, "expected_profit_not_positive")
        if estimated_cost_to_target / expected_profit > Decimal(str(self.config.risk.max_fee_slippage_to_target_ratio)):
            return await self._reject_and_save(state, "fees_slippage_too_large_vs_target")
        precise_rr = abs(target - entry) / stop_distance
        if precise_rr < Decimal(str(self.config.risk.min_rr)):
            return await self._reject_and_save(state, "precise_rr_below_minimum")

        approved = ApprovedOrder(
            client_order_id=uuid4().hex,
            symbol=signal.symbol,
            side=signal.side,
            order_type=order_type,
            quantity=contracts,
            entry=entry,
            stop_loss=stop,
            take_profit=target,
            approval_id=uuid4().hex,
            risk_amount=risk_amount,
            base_quantity=base_quantity,
            contract_size=market.contract_size,
            effective_risk=effective_risk,
        )
        state.trades_today += 1
        await self._save_state()
        return approved

    async def record_trade_result(self, pnl_after_costs: Decimal, *, timestamp_ms: int | None = None) -> None:
        """Update UTC-day realized PnL and loss streak after a completed trade."""
        now = timestamp_ms if timestamp_ms is not None else utc_now_ms()
        state = self._ensure_state(now, Decimal("0"))
        state.realized_pnl += pnl_after_costs
        if pnl_after_costs < 0:
            state.consecutive_losses += 1
            if state.consecutive_losses >= self.config.risk.max_consecutive_losses:
                state.cooldown_until = now + self.config.risk.cooldown_minutes * 60_000
        else:
            state.consecutive_losses = 0
            state.cooldown_until = 0
        await self._save_state()

    async def update_unrealized(self, pnl: Decimal, *, timestamp_ms: int | None = None, equity: Decimal | None = None) -> None:
        """Persist latest unrealized PnL so daily loss gates include open risk."""
        now = timestamp_ms if timestamp_ms is not None else utc_now_ms()
        state = self._ensure_state(now, equity if equity is not None else Decimal("0"))
        state.unrealized_pnl = pnl
        limit = state.start_equity * Decimal(str(self.config.risk.daily_loss_limit_pct)) / Decimal("100")
        if state.realized_pnl + state.unrealized_pnl <= -limit:
            state.halted_until = self._next_utc_day_ms(now)
        await self._save_state()

    async def _reject_and_save(self, state: RiskState, reason: str) -> RiskRejection:
        """Persist risk state even when a size or precision check rejects the order."""
        await self._save_state()
        return RiskRejection((reason,))

    def _ensure_state(self, now_ms: int, equity: Decimal) -> RiskState:
        """Load the current day state or roll counters at the UTC date boundary."""
        today = utc_day_key(now_ms)
        if self.state is None:
            self.state = RiskState(today, equity)
        elif self.state.utc_day != today:
            self.state = RiskState(today, equity)
        return self.state

    async def _save_state(self) -> None:
        """Persist only risk counters and timestamps, never credentials or config secrets."""
        if self.database is None or self.state is None:
            return
        state = self.state
        await self.database.persist_risk_state(
            utc_day=state.utc_day,
            start_equity=state.start_equity,
            realized_pnl=state.realized_pnl,
            unrealized_pnl=state.unrealized_pnl,
            trades_today=state.trades_today,
            consecutive_losses=state.consecutive_losses,
            cooldown_until=state.cooldown_until,
            halted_until=state.halted_until,
        )

    def _price_precision(self, value: Decimal, symbol: str, market: ExchangeMarket, exchange: object | None) -> Decimal:
        """Round prices through CCXT's loaded market helper or loaded tick size."""
        if exchange is not None:
            helper = getattr(exchange, "price_to_precision", None)
            if helper is None:
                raise ValueError("exchange lacks price_to_precision")
            return Decimal(str(helper(symbol, str(value))))
        if market.price_tick is None:
            raise ValueError("price tick missing")
        return round_to_tick(value, market.price_tick)

    def _amount_precision(self, contracts: Decimal, symbol: str, market: ExchangeMarket, exchange: object | None) -> Decimal:
        """Round contract quantity down and cross-check CCXT precision when provided."""
        candidate = contracts
        if exchange is not None:
            helper = getattr(exchange, "amount_to_precision", None)
            if helper is None:
                raise ValueError("exchange lacks amount_to_precision")
            ccxt_amount = Decimal(str(helper(symbol, str(contracts))))
            candidate = min(candidate, ccxt_amount)
        if market.amount_step is not None:
            candidate = round_down_step(candidate, market.amount_step)
        elif exchange is None:
            raise ValueError("amount step missing")
        return candidate

    @staticmethod
    def _valid_geometry(signal: Signal) -> bool:
        """Check directional SL/TP ordering before any precision conversion."""
        return RiskManager._valid_geometry_values(signal.side, signal.entry, signal.stop_loss, signal.take_profit)

    @staticmethod
    def _valid_geometry_values(side: Side, entry: Decimal, stop: Decimal, target: Decimal) -> bool:
        """Check long/short protective price ordering."""
        return stop < entry < target if side == Side.LONG else target < entry < stop

    @staticmethod
    def _next_utc_day_ms(timestamp_ms: int) -> int:
        """Return the next midnight boundary in UTC as epoch milliseconds."""
        current = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
        next_day = datetime.combine(current.date() + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
        return int(next_day.timestamp() * 1000)
