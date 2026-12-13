"""Shared executor contract, conservative paper fills, and protected live execution."""
from __future__ import annotations

import asyncio
import hashlib
import random
import time
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any

from loguru import logger

from config import AppConfig, Secrets
from core.models import ApprovedOrder, OrderType, Position, Side, Trade
from core.risk_manager import RiskManager
from core.storage import Database
from core.utils import utc_now_ms


class Executor(ABC):
    """One interface for paper and live position operations."""

    @abstractmethod
    async def open_position(self, order: ApprovedOrder) -> Position | None:
        """Open or queue a risk-approved position."""

    @abstractmethod
    async def close_position(self, position_id: str, reason: str) -> Position:
        """Close one open position and return its completed record."""

    @abstractmethod
    async def modify_sl_tp(self, position_id: str, stop_loss: Decimal, take_profit: Decimal) -> Position:
        """Replace protective levels without removing position protection."""

    @abstractmethod
    async def get_positions(self) -> list[Position]:
        """Return open positions."""

    @abstractmethod
    async def get_balance(self) -> Decimal:
        """Return available quote balance."""


class PaperExecutor(Executor):
    """Simulate fills, fees, slippage, funding, and always-present stop levels."""

    def __init__(self, config: AppConfig, *, starting_balance: Decimal | None = None, database: Database | None = None) -> None:
        self.config = config
        self.database = database
        stored_account = database.load_latest_equity_snapshot() if database is not None and starting_balance is None else None
        self.balance = starting_balance if starting_balance is not None else Decimal(stored_account.balance) if stored_account is not None else Decimal(str(config.paper.starting_balance_usdt))
        restored = database.load_open_positions() if database is not None else []
        self.positions: dict[str, Position] = {position.id: position for position in restored}
        self.pending: dict[str, ApprovedOrder] = {}
        self.trades: list[Trade] = []
        self.last_prices: dict[str, Decimal] = {}
        self.books: dict[str, tuple[Decimal, Decimal]] = {}
        self._processed_client_ids: set[str] = {position.id for position in restored}
        self._next_funding_ms: dict[str, int] = {}
        self.margin_used = Decimal("0")
        for position in restored:
            self.margin_used += position.margin
            self._next_funding_ms[position.id] = (position.opened_at // 28_800_000 + 1) * 28_800_000

    async def open_position(self, order: ApprovedOrder) -> Position | None:
        """Accept only risk-issued orders and refuse duplicate client IDs."""
        if not isinstance(order, ApprovedOrder):
            raise TypeError("PaperExecutor requires an ApprovedOrder from RiskManager")
        if order.client_order_id in self._processed_client_ids:
            raise ValueError("duplicate client_order_id")
        self._processed_client_ids.add(order.client_order_id)
        if order.order_type == OrderType.LIMIT:
            self.pending[order.client_order_id] = order
            return None
        position = self._fill(order, self._market_entry_price(order), self.config.fees.taker_bps)
        await self._persist_position(position)
        await self._persist_account(position.opened_at)
        return position

    async def close_position(self, position_id: str, reason: str) -> Position:
        """Close at the latest quote with adverse market slippage."""
        position = self._open_position(position_id)
        exit_price = self._market_exit_price(position)
        closed = self._close(position, exit_price, reason, self.config.fees.taker_bps, apply_slippage=True)
        await self._persist_position(closed)
        await self._persist_trade(self.trades[-1])
        await self._persist_account(closed.closed_at or utc_now_ms())
        return closed

    async def modify_sl_tp(self, position_id: str, stop_loss: Decimal, take_profit: Decimal) -> Position:
        """Update both protection levels only when their side ordering stays valid."""
        position = self._open_position(position_id)
        valid = stop_loss < position.entry < take_profit if position.side == Side.LONG else take_profit < position.entry < stop_loss
        if not valid:
            raise ValueError("invalid stop-loss/take-profit ordering")
        updated = position.model_copy(update={"stop_loss": stop_loss, "take_profit": take_profit})
        self.positions[position_id] = updated
        await self._persist_position(updated)
        return updated

    async def get_positions(self) -> list[Position]:
        """Return a new list of currently open protected positions."""
        return [position for position in self.positions.values() if position.closed_at is None]

    async def get_balance(self) -> Decimal:
        """Return simulator cash balance after fees, funding, and realized PnL."""
        return self.balance

    async def on_trade(self, symbol: str, price: Decimal, amount: Decimal, *, timestamp_ms: int | None = None) -> list[Position]:
        """Fill limits only after a positive-volume trade moves through the limit."""
        timestamp = timestamp_ms if timestamp_ms is not None else utc_now_ms()
        self.last_prices[symbol] = price
        filled: list[Position] = []
        if amount <= 0:
            return filled
        for client_id, order in list(self.pending.items()):
            through = price < order.entry if order.side == Side.LONG else price > order.entry
            if order.symbol == symbol and through:
                position = self._fill(order, order.entry, self.config.fees.maker_bps, timestamp_ms=timestamp)
                await self._persist_position(position)
                await self._persist_account(timestamp)
                filled.append(position)
                del self.pending[client_id]
        return filled

    async def on_price_tick(self, symbol: str, bid: Decimal, ask: Decimal, last: Decimal, *, timestamp_ms: int | None = None) -> list[Position]:
        """Check every tick for SL/TP; if both conditions occur, stop wins."""
        if bid <= 0 or ask <= bid or last <= 0:
            raise ValueError("invalid tick prices")
        timestamp = timestamp_ms if timestamp_ms is not None else utc_now_ms()
        self.books[symbol] = (bid, ask)
        self.last_prices[symbol] = last
        await self._apply_funding(timestamp)
        closed: list[Position] = []
        for position in list(self.positions.values()):
            if position.symbol != symbol or position.closed_at is not None:
                continue
            market_price = bid if position.side == Side.LONG else ask
            stop_hit = market_price <= position.stop_loss if position.side == Side.LONG else market_price >= position.stop_loss
            target_hit = market_price >= position.take_profit if position.side == Side.LONG else market_price <= position.take_profit
            if stop_hit:
                close_price = market_price
                result = self._close(position, close_price, "stop_loss", self.config.fees.taker_bps, apply_slippage=True, timestamp_ms=timestamp)
                await self._persist_position(result)
                await self._persist_trade(self.trades[-1])
                await self._persist_account(timestamp)
                closed.append(result)
            elif target_hit:
                result = self._close(position, position.take_profit, "take_profit", self.config.fees.maker_bps, apply_slippage=False, timestamp_ms=timestamp)
                await self._persist_position(result)
                await self._persist_trade(self.trades[-1])
                await self._persist_account(timestamp)
                closed.append(result)
        return closed

    async def on_candle(self, symbol: str, high: Decimal, low: Decimal, close: Decimal, *, timestamp_ms: int | None = None) -> list[Position]:
        """Check candle extremes conservatively, assuming SL before TP if both hit."""
        if low > high or close <= 0:
            raise ValueError("invalid candle prices")
        timestamp = timestamp_ms if timestamp_ms is not None else utc_now_ms()
        self.last_prices[symbol] = close
        await self._apply_funding(timestamp)
        closed: list[Position] = []
        for position in list(self.positions.values()):
            if position.symbol != symbol or position.closed_at is not None:
                continue
            stop_hit = low <= position.stop_loss if position.side == Side.LONG else high >= position.stop_loss
            target_hit = high >= position.take_profit if position.side == Side.LONG else low <= position.take_profit
            if stop_hit:
                stop_fill = min(low, position.stop_loss) if position.side == Side.LONG else max(high, position.stop_loss)
                result = self._close(position, stop_fill, "stop_loss", self.config.fees.taker_bps, apply_slippage=True, timestamp_ms=timestamp)
                await self._persist_position(result)
                await self._persist_trade(self.trades[-1])
                await self._persist_account(timestamp)
                closed.append(result)
            elif target_hit:
                result = self._close(position, position.take_profit, "take_profit", self.config.fees.maker_bps, apply_slippage=False, timestamp_ms=timestamp)
                await self._persist_position(result)
                await self._persist_trade(self.trades[-1])
                await self._persist_account(timestamp)
                closed.append(result)
        return closed

    async def cancel_pending(self, client_order_id: str) -> None:
        """Remove one unfilled paper limit order."""
        self.pending.pop(client_order_id, None)

    async def close_all_positions(self, reason: str = "kill_switch") -> list[Position]:
        """Close all positions at available paper prices for orderly shutdown."""
        results: list[Position] = []
        for position in list(await self.get_positions()):
            results.append(await self.close_position(position.id, reason))
        self.pending.clear()
        return results

    def _fill(self, order: ApprovedOrder, entry_price: Decimal, fee_bps: float, *, timestamp_ms: int | None = None) -> Position:
        """Open a base-coin position and deduct its entry fee immediately."""
        if entry_price <= 0 or order.base_quantity <= 0 or order.contract_size <= 0:
            raise ValueError("invalid fill quantity or price")
        timestamp = timestamp_ms if timestamp_ms is not None else utc_now_ms()
        entry_fee = self._notional_fee(order.base_quantity, entry_price, fee_bps)
        margin = order.base_quantity * entry_price / Decimal(self.config.exchange.leverage_cap)
        position = Position(
            id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=order.base_quantity,
            entry=entry_price,
            stop_loss=order.stop_loss,
            take_profit=order.take_profit,
            opened_at=timestamp,
            fees=entry_fee,
            margin=margin,
        )
        self.balance -= entry_fee
        self.margin_used += margin
        self.positions[position.id] = position
        self._next_funding_ms[position.id] = (timestamp // 28_800_000 + 1) * 28_800_000
        return position

    def _close(self, position: Position, exit_price: Decimal, reason: str, fee_bps: float, *, apply_slippage: bool, timestamp_ms: int | None = None) -> Position:
        """Realize directional PnL and subtract exit fees and adverse slippage."""
        timestamp = timestamp_ms if timestamp_ms is not None else utc_now_ms()
        fill_price = self._slipped_price(exit_price, position.side, closing=True) if apply_slippage else exit_price
        exit_fee = self._notional_fee(position.quantity, fill_price, fee_bps)
        gross = (fill_price - position.entry) * position.quantity if position.side == Side.LONG else (position.entry - fill_price) * position.quantity
        self.balance += gross - exit_fee
        self.margin_used = max(Decimal("0"), self.margin_used - position.margin)
        net = gross - position.fees - exit_fee + position.funding
        closed = position.model_copy(update={"exit_price": fill_price, "closed_at": timestamp, "realized_pnl": net, "fees": position.fees + exit_fee})
        self.positions[position.id] = closed
        self.trades.append(Trade(trade_id=position.id, symbol=position.symbol, side=position.side, quantity=position.quantity, entry=position.entry, exit=fill_price, pnl=net, fees=closed.fees, opened_at=position.opened_at, closed_at=timestamp))
        self._next_funding_ms.pop(position.id, None)
        logger.info("Paper position {} closed ({}) pnl={}", position.id, reason, net)
        return closed

    def _market_entry_price(self, order: ApprovedOrder) -> Decimal:
        """Use ask for a long or bid for a short, then apply adverse slippage."""
        quote = self.books.get(order.symbol)
        if quote:
            price = quote[1] if order.side == Side.LONG else quote[0]
        elif order.symbol in self.last_prices:
            price = self.last_prices[order.symbol]
        else:
            raise ValueError("market price unavailable for paper market order")
        return self._slipped_price(price, order.side, closing=False)

    def _market_exit_price(self, position: Position) -> Decimal:
        """Use bid to close a long or ask to close a short, then apply slippage."""
        quote = self.books.get(position.symbol)
        if quote:
            return quote[0] if position.side == Side.LONG else quote[1]
        if position.symbol not in self.last_prices:
            raise ValueError("market price unavailable for paper close")
        return self.last_prices[position.symbol]

    def _slipped_price(self, price: Decimal, side: Side, *, closing: bool) -> Decimal:
        """Apply configured adverse slippage for the aggressive fill side."""
        rate = Decimal(str(self.config.fees.slippage_bps)) / Decimal("10000")
        adverse_down = (side == Side.SHORT and not closing) or (side == Side.LONG and closing)
        return price * (Decimal("1") - rate if adverse_down else Decimal("1") + rate)

    @staticmethod
    def _notional_fee(quantity: Decimal, price: Decimal, fee_bps: float) -> Decimal:
        """Calculate one-sided quote fee from Decimal base quantity and price."""
        return quantity * price * Decimal(str(fee_bps)) / Decimal("10000")

    async def _apply_funding(self, timestamp_ms: int) -> None:
        """Charge/credit the configured simplified funding rate every eight hours."""
        interval = 28_800_000
        rate = Decimal(str(self.config.paper.funding_bps_per_8h)) / Decimal("10000")
        for position in list(self.positions.values()):
            if position.closed_at is not None:
                continue
            due = self._next_funding_ms.get(position.id, 0)
            funding = position.funding
            while due and due <= timestamp_ms:
                signed = position.quantity * self.last_prices.get(position.symbol, position.entry) * rate
                funding += -signed if position.side == Side.LONG else signed
                due += interval
            if due:
                self._next_funding_ms[position.id] = due
            delta = funding - position.funding
            if delta:
                self.balance += delta
                updated = position.model_copy(update={"funding": funding})
                self.positions[position.id] = updated
                await self._persist_position(updated)
                await self._persist_account(timestamp_ms)

    async def _persist_position(self, position: Position) -> None:
        """Persist a protected paper position when storage is configured."""
        if self.database is not None:
            await self.database.persist_position(position)

    async def _persist_trade(self, trade: Trade) -> None:
        """Persist a completed paper trade when storage is configured."""
        if self.database is not None:
            await self.database.persist_trade(trade)

    async def _persist_account(self, timestamp_ms: int) -> None:
        """Persist cash after fees, PnL, and funding for restart recovery."""
        if self.database is not None:
            await self.database.persist_equity_snapshot(timestamp_ms, self.balance, self.balance, Decimal("0"))

    def _open_position(self, position_id: str) -> Position:
        """Return a position or raise a clear missing/closed error."""
        position = self.positions.get(position_id)
        if position is None or position.closed_at is not None:
            raise KeyError(f"open paper position not found: {position_id}")
        if position.stop_loss <= 0:
            raise RuntimeError("paper position is missing its mandatory stop loss")
        return position


class LiveExecutor(Executor):
    """MEXC swap executor with risk-issued orders and separate exchange trigger protection."""

    def __init__(self, exchange: Any, config: AppConfig, risk_manager: RiskManager, *, dry_check: bool = True, database: Database | None = None) -> None:
        self.exchange = exchange
        self.config = config
        self.risk_manager = risk_manager
        self.dry_check_only = dry_check
        self.database = database
        restored = database.load_open_positions() if database is not None else []
        self.positions: dict[str, Position] = {position.id: position for position in restored}
        self._processed_client_ids: set[str] = database.load_order_ids() if database is not None else set()
        self._closed: dict[str, Position] = {}

    async def initialize(self) -> None:
        """Load markets, set isolated/cross mode and leverage for both directions, then reconcile."""
        if not self.exchange.has.get("setMarginMode") or not self.exchange.has.get("setLeverage"):
            raise RuntimeError("installed MEXC client lacks leverage or margin-mode support")
        await self.exchange.load_markets()
        open_type = 1 if self.config.exchange.margin_mode == "isolated" else 2
        for symbol in self.config.exchange.symbols:
            for side, position_type in (("long", 1), ("short", 2)):
                await self.exchange.set_margin_mode(self.config.exchange.margin_mode, symbol, {"leverage": self.config.exchange.leverage_cap, "direction": side})
                await self.exchange.set_leverage(self.config.exchange.leverage_cap, symbol, {"openType": open_type, "positionType": position_type})
        await self.reconcile()

    async def open_position(self, order: ApprovedOrder) -> Position | None:
        """Submit a risk-approved entry and attach SL/TP trigger orders to every fill."""
        if not isinstance(order, ApprovedOrder):
            raise TypeError("LiveExecutor requires an ApprovedOrder from RiskManager")
        formatted = self.dry_check_order(order)
        if self.dry_check_only:
            raise RuntimeError("live order submission is disabled in dry-check mode")
        if order.client_order_id in self._processed_client_ids:
            raise ValueError("client_order_id has already been submitted")
        self._processed_client_ids.add(order.client_order_id)
        if self.database is not None:
            await self.database.persist_order(order.client_order_id, order.symbol, "submitting", order.model_dump(mode="json"), order.approved_at)
        params = self._order_params(order.client_order_id, position_side=order.side, reduce_only=False)
        price: Decimal | None = formatted["entry"] if order.order_type == OrderType.LIMIT else None
        entry_response = await self._submit_idempotently(order.symbol, order.order_type.value, self._entry_side(order.side), formatted["amount"], price, params, order.client_order_id)
        filled_response = await self._await_or_cancel_partial(entry_response, order.symbol)
        filled_contracts = Decimal(str(filled_response.get("filled") or 0))
        if filled_contracts <= 0:
            if self.database is not None:
                await self.database.persist_order(order.client_order_id, order.symbol, "unfilled", filled_response, order.approved_at)
            return None
        if filled_contracts > formatted["amount"]:
            await self._emergency_close(order.symbol, order.side, filled_contracts, order.client_order_id, None)
            raise RuntimeError("exchange reported a fill larger than the approved quantity")
        average = Decimal(str(filled_response.get("average") or formatted["entry"]))
        base_quantity = filled_contracts * order.contract_size
        position_id = order.client_order_id
        stop_id = self._child_client_id(order.client_order_id, "SL")
        target_id = self._child_client_id(order.client_order_id, "TP")
        try:
            stop_order = await self._submit_trigger(order, stop_id, filled_contracts, order.stop_loss, is_stop=True)
        except Exception as exc:
            logger.critical("Exchange stop-loss attachment failed ({}); closing filled position", type(exc).__name__)
            await self._emergency_close(order.symbol, order.side, filled_contracts, order.client_order_id, None)
            if self.database is not None:
                await self.database.persist_order(order.client_order_id, order.symbol, "closed_after_stop_failure", {"error_type": type(exc).__name__}, order.approved_at)
            return None
        try:
            target_order = await self._submit_trigger(order, target_id, filled_contracts, order.take_profit, is_stop=False)
        except Exception as exc:
            logger.critical("Exchange take-profit attachment failed ({}); closing protected position", type(exc).__name__)
            await self._emergency_close(order.symbol, order.side, filled_contracts, order.client_order_id, None)
            await self._cancel_trigger(stop_order, order.symbol)
            return None
        position_raw = await self._matching_exchange_position(order.symbol, order.side)
        position_info = (position_raw or {}).get("info") or {}
        position = Position(
            id=position_id,
            symbol=order.symbol,
            side=order.side,
            quantity=base_quantity,
            entry=average,
            stop_loss=order.stop_loss,
            take_profit=order.take_profit,
            opened_at=int(filled_response.get("timestamp") or utc_now_ms()),
            fees=self._order_fee(filled_response),
            margin=base_quantity * average / Decimal(self.config.exchange.leverage_cap),
            exchange_position_id=str(position_info["positionId"]) if position_info.get("positionId") is not None else None,
            stop_order_id=str(stop_order.get("id")) if stop_order.get("id") is not None else stop_id,
            take_profit_order_id=str(target_order.get("id")) if target_order.get("id") is not None else target_id,
        )
        self.positions[position.id] = position
        if self.database is not None:
            await self.database.persist_position(position)
            await self.database.persist_order(order.client_order_id, order.symbol, "protected", {"entry": filled_response, "stop": stop_order, "take_profit": target_order}, order.approved_at)
        return position

    def dry_check_order(self, order: ApprovedOrder) -> dict[str, Decimal | str]:
        """Format and validate an approved order with CCXT precision and market limits."""
        market = self.exchange.market(order.symbol)
        amount_text = self.exchange.amount_to_precision(order.symbol, str(order.quantity))
        entry_text = self.exchange.price_to_precision(order.symbol, str(order.entry))
        stop_text = self.exchange.price_to_precision(order.symbol, str(order.stop_loss))
        target_text = self.exchange.price_to_precision(order.symbol, str(order.take_profit))
        amount, entry, stop, target = map(Decimal, map(str, (amount_text, entry_text, stop_text, target_text)))
        contract_size = Decimal(str(market.get("contractSize") or 1))
        if contract_size != order.contract_size:
            raise ValueError("contract_size_mismatch")
        if amount <= 0 or amount > order.quantity:
            raise ValueError("amount_precision_invalid_or_rounded_up")
        if amount * contract_size != order.base_quantity:
            raise ValueError("base_quantity_contract_conversion_mismatch")
        valid = stop < entry < target if order.side == Side.LONG else target < entry < stop
        if not valid:
            raise ValueError("invalid_protection_after_precision")
        limits = market.get("limits") or {}
        min_amount = (limits.get("amount") or {}).get("min")
        min_notional = (limits.get("cost") or {}).get("min")
        notional = amount * contract_size * entry
        if min_amount is None or min_notional is None:
            raise ValueError("market_limits_unavailable")
        if amount < Decimal(str(min_amount)) or notional < Decimal(str(min_notional)):
            raise ValueError("size_below_min")
        return {"symbol": order.symbol, "amount": amount, "entry": entry, "stop_loss": stop, "take_profit": target, "notional": notional}

    async def close_position(self, position_id: str, reason: str) -> Position:
        """Close a position reduce-only while its exchange stop remains active, then cancel triggers."""
        position = self.positions.get(position_id)
        if position is None or position.closed_at is not None:
            raise KeyError(f"live position not found: {position_id}")
        contracts = position.quantity / (Decimal(str(self.exchange.market(position.symbol).get("contractSize") or 1)))
        client_id = self._child_client_id(position.id, "CLOSE")
        params = self._order_params(client_id, position_side=position.side, reduce_only=True, position_id=position.exchange_position_id)
        response = await self._submit_idempotently(position.symbol, "market", self._exit_side(position.side), contracts, None, params, client_id)
        response = await self._await_or_cancel_partial(response, position.symbol)
        filled = Decimal(str(response.get("filled") or 0))
        if filled <= 0:
            raise RuntimeError("exchange close order did not report a fill")
        if filled < contracts:
            logger.critical("Live close was partial; keeping existing stop protection and reconciling remainder")
            raise RuntimeError("exchange close was only partially filled")
        exit_price = Decimal(str(response.get("average") or position.entry))
        closed_at = int(response.get("timestamp") or utc_now_ms())
        gross = (exit_price - position.entry) * position.quantity if position.side == Side.LONG else (position.entry - exit_price) * position.quantity
        exit_fee = self._order_fee(response)
        closed = position.model_copy(update={"exit_price": exit_price, "closed_at": closed_at, "realized_pnl": gross - position.fees - exit_fee + position.funding, "fees": position.fees + exit_fee})
        self.positions.pop(position_id, None)
        self._closed[position_id] = closed
        await self._cancel_trigger_id(position.stop_order_id, position.symbol)
        await self._cancel_trigger_id(position.take_profit_order_id, position.symbol)
        if self.database is not None:
            await self.database.persist_position(closed)
            await self.database.persist_trade(Trade(trade_id=closed.id, symbol=closed.symbol, side=closed.side, quantity=closed.quantity, entry=closed.entry, exit=exit_price, pnl=closed.realized_pnl, fees=closed.fees, opened_at=closed.opened_at, closed_at=closed_at))
            await self.database.persist_order(client_id, position.symbol, f"closed:{reason}", response, closed_at)
        logger.info("Live position {} closed ({}) pnl={}", position_id, reason, closed.realized_pnl)
        return closed

    async def modify_sl_tp(self, position_id: str, stop_loss: Decimal, take_profit: Decimal) -> Position:
        """Place replacement triggers before canceling existing protection."""
        position = self.positions.get(position_id)
        if position is None:
            raise KeyError(f"live position not found: {position_id}")
        valid = stop_loss < position.entry < take_profit if position.side == Side.LONG else take_profit < position.entry < stop_loss
        if not valid:
            raise ValueError("invalid stop-loss/take-profit ordering")
        contracts = position.quantity / Decimal(str(self.exchange.market(position.symbol).get("contractSize") or 1))
        template = ApprovedOrder(
            client_order_id=position.id,
            symbol=position.symbol,
            side=position.side,
            order_type=OrderType.LIMIT,
            quantity=contracts,
            entry=position.entry,
            stop_loss=stop_loss,
            take_profit=take_profit,
            approval_id=f"modify-{position.id}",
            risk_amount=Decimal("1"),
            base_quantity=position.quantity,
            contract_size=Decimal(str(self.exchange.market(position.symbol).get("contractSize") or 1)),
            effective_risk=abs(position.entry - stop_loss) * position.quantity,
        )
        new_stop_id = self._child_client_id(position.id, f"SL{utc_now_ms()}")
        new_target_id = self._child_client_id(position.id, f"TP{utc_now_ms()}")
        new_stop = await self._submit_trigger(template, new_stop_id, contracts, stop_loss, is_stop=True)
        try:
            new_target = await self._submit_trigger(template, new_target_id, contracts, take_profit, is_stop=False)
        except Exception:
            await self._cancel_trigger(new_stop, position.symbol)
            raise
        updated = position.model_copy(update={"stop_loss": stop_loss, "take_profit": take_profit, "stop_order_id": str(new_stop.get("id") or new_stop_id), "take_profit_order_id": str(new_target.get("id") or new_target_id)})
        self.positions[position_id] = updated
        await self._cancel_trigger_id(position.stop_order_id, position.symbol)
        await self._cancel_trigger_id(position.take_profit_order_id, position.symbol)
        if self.database is not None:
            await self.database.persist_position(updated)
        return updated

    async def get_positions(self) -> list[Position]:
        """Return current exchange-reconciled open positions from the local protected ledger."""
        return [position for position in self.positions.values() if position.closed_at is None]

    async def get_balance(self) -> Decimal:
        """Fetch total USDT balance through the inspected ccxt method."""
        balance = await self.exchange.fetch_balance()
        value = (balance.get("USDT") or {}).get("total")
        if value is None:
            raise RuntimeError("USDT total balance missing")
        return Decimal(str(value))

    async def close_all_positions(self, reason: str = "kill_switch") -> list[Position]:
        """Cancel this bot's entries, close positions, reconcile, then remove orphan triggers."""
        closed: list[Position] = []
        errors = await self._cancel_known_open_orders(trigger=False)
        for position in list(self.positions.values()):
            try:
                closed.append(await self.close_position(position.id, reason))
            except Exception as exc:
                logger.critical("Live shutdown close failed for {} ({})", position.symbol, type(exc).__name__)
                errors.append(type(exc).__name__)
        await self.reconcile()
        errors.extend(await self._cancel_known_open_orders(trigger=False))
        active = [item for item in await self.exchange.fetch_positions(self.config.exchange.symbols) if Decimal(str(item.get("contracts") or 0)) > 0]
        if not active:
            errors.extend(await self._cancel_known_open_orders(trigger=True))
        if errors:
            raise RuntimeError("live shutdown left unresolved order/close actions: " + ", ".join(errors))
        return closed

    async def _cancel_known_open_orders(self, *, trigger: bool) -> list[str]:
        """Cancel only orders whose external IDs belong to this bot, preserving unrelated orders."""
        errors: list[str] = []
        known_ids = set(self._processed_client_ids)
        for position in self.positions.values():
            known_ids.update(value for value in (position.stop_order_id, position.take_profit_order_id) if value)
            known_ids.update(self._child_client_id(position.id, role) for role in ("SL", "TP", "CLOSE"))
        for parent_id in self._processed_client_ids:
            known_ids.update(self._child_client_id(parent_id, role) for role in ("SL", "TP"))
        params = {"trigger": True} if trigger else {}
        for symbol in self.config.exchange.symbols:
            try:
                orders = await self.exchange.fetch_open_orders(symbol, params=params)
            except Exception as exc:
                logger.critical("Could not list {} orders for shutdown ({})", "trigger" if trigger else "regular", type(exc).__name__)
                errors.append(type(exc).__name__)
                continue
            for order in orders:
                if not any(self._matches_order_id(order, client_id) for client_id in known_ids):
                    continue
                order_id = order.get("id")
                if order_id is None:
                    errors.append("matched_order_missing_exchange_id")
                    logger.critical("Matched bot order has no exchange ID during shutdown")
                    continue
                try:
                    await self.exchange.cancel_order(str(order_id), symbol, params)
                except Exception as exc:
                    errors.append(type(exc).__name__)
                    logger.critical("Could not cancel bot {} order during shutdown ({})", "trigger" if trigger else "regular", type(exc).__name__)
        return errors

    async def reconcile(self) -> None:
        """Compare exchange positions with local protection and close any untracked exposure."""
        raw_positions = await self.exchange.fetch_positions(self.config.exchange.symbols)
        active = [item for item in raw_positions if Decimal(str(item.get("contracts") or 0)) > 0]
        matched_ids: set[str] = set()
        for raw in active:
            symbol = str(raw.get("symbol") or "")
            side = Side.LONG if raw.get("side") == "long" else Side.SHORT
            local = next((item for item in self.positions.values() if item.symbol == symbol and item.side == side and item.closed_at is None), None)
            contracts = Decimal(str(raw.get("contracts") or 0))
            market = self.exchange.market(symbol)
            base_quantity = contracts * Decimal(str(raw.get("contractSize") or market.get("contractSize") or 1))
            position_id = str((raw.get("info") or {}).get("positionId") or "")
            if local is None:
                logger.critical("Untracked live {} position found for {}; closing it", side.value, symbol)
                await self._emergency_close(symbol, side, contracts, self._child_client_id(symbol, f"RECON{utc_now_ms()}"), position_id or None)
                continue
            matched_ids.add(local.id)
            trigger_orders = await self.exchange.fetch_open_orders(symbol, params={"trigger": True})
            protected = any(self._matches_order_id(item, local.stop_order_id) for item in trigger_orders)
            if not protected:
                logger.critical("Live stop protection missing for {}; closing position", symbol)
                await self._emergency_close(symbol, side, contracts, self._child_client_id(local.id, f"RECON{utc_now_ms()}"), position_id or local.exchange_position_id)
                self.positions.pop(local.id, None)
                closed = local.model_copy(update={"closed_at": utc_now_ms(), "exit_price": local.entry, "realized_pnl": local.funding - local.fees})
                self._closed[local.id] = closed
                if self.database is not None:
                    await self.database.persist_position(closed)
                continue
            if base_quantity != local.quantity or raw.get("entryPrice") is not None and Decimal(str(raw["entryPrice"])) != local.entry:
                logger.warning("Reconciled size or entry discrepancy for {} from exchange position", symbol)
                updated = local.model_copy(update={"quantity": base_quantity, "entry": Decimal(str(raw.get("entryPrice") or local.entry)), "exchange_position_id": position_id or local.exchange_position_id})
                self.positions[local.id] = updated
                if self.database is not None:
                    await self.database.persist_position(updated)
        for local_id, local in list(self.positions.items()):
            if local_id not in matched_ids:
                logger.warning("Local live position {} is absent at exchange; reconciling closed", local_id)
                closed = local.model_copy(update={"closed_at": utc_now_ms(), "exit_price": None, "realized_pnl": local.funding - local.fees})
                self.positions.pop(local_id, None)
                self._closed[local_id] = closed
                if self.database is not None:
                    await self.database.persist_position(closed)

    async def _submit_trigger(self, order: ApprovedOrder, client_id: str, contracts: Decimal, trigger_price: Decimal, *, is_stop: bool) -> dict[str, Any]:
        """Place a MEXC market trigger order using inspected triggerPrice/triggerDirection parameters."""
        params = self._order_params(client_id, position_side=order.side, reduce_only=True)
        params.update({"triggerPrice": str(trigger_price), "triggerDirection": self._trigger_direction(order.side, is_stop)})
        return await self._submit_idempotently(order.symbol, "market", self._exit_side(order.side), contracts, None, params, client_id, trigger=True)

    async def _submit_idempotently(self, symbol: str, order_type: str, side: str, amount: Decimal, price: Decimal | None, params: dict[str, Any], client_order_id: str, *, trigger: bool = False) -> dict[str, Any]:
        """Check client ID before each bounded retry and use exponential jitter for CCXT network errors."""
        import ccxt

        retryable = (ccxt.NetworkError, ccxt.ExchangeNotAvailable, ccxt.RateLimitExceeded, ccxt.RequestTimeout)
        attempts = self.config.execution.retry_attempts
        for attempt in range(attempts):
            existing = await self._find_open_order(symbol, client_order_id, trigger=trigger)
            if existing is not None:
                return existing
            try:
                return await self.exchange.create_order(symbol, order_type, side, amount, price, params)
            except retryable as exc:
                if attempt + 1 >= attempts:
                    raise
                logger.warning("Live order request failed ({}) attempt {}/{}", type(exc).__name__, attempt + 1, attempts)
                delay = min(30.0, 0.5 * (2**attempt)) * random.uniform(0.8, 1.2)
                await asyncio.sleep(delay)
        raise RuntimeError("unreachable live retry state")

    async def _find_open_order(self, symbol: str, client_order_id: str, *, trigger: bool) -> dict[str, Any] | None:
        """Search open orders and MEXC's external-ID endpoint before any retry."""
        params = {"trigger": True} if trigger else {}
        orders = await self.exchange.fetch_open_orders(symbol, params=params)
        for order in orders:
            if self._matches_order_id(order, client_order_id):
                return order
        if trigger:
            return None
        lookup = getattr(self.exchange, "contractPrivateGetOrderExternalSymbolExternalOid", None)
        if lookup is None:
            raise RuntimeError("installed MEXC client lacks external order-ID lookup; refusing retry")
        market = self.exchange.market(symbol)
        try:
            response = await lookup({"symbol": market["id"], "external_oid": client_order_id})
        except Exception as exc:
            import ccxt

            message = str(exc).lower()
            not_found = isinstance(exc, ccxt.OrderNotFound) or "2040" in message or "order does not exist" in message
            if not_found:
                return None
            raise
        raw = (response or {}).get("data")
        if not raw:
            return None
        parsed = self.exchange.parse_order(raw, market)
        return parsed if self._matches_order_id(parsed, client_order_id) else None

    async def _await_or_cancel_partial(self, order: dict[str, Any], symbol: str) -> dict[str, Any]:
        """Poll bounded fill state and cancel an unfilled remainder before protecting partial size."""
        response = order
        if response.get("status") == "closed" or not response.get("id"):
            return response
        deadline = time.monotonic() + self.config.execution.entry_fill_timeout_sec
        while time.monotonic() < deadline and response.get("status") in ("open", "pending"):
            await asyncio.sleep(min(0.5, max(0.05, deadline - time.monotonic())))
            response = await self.exchange.fetch_order(str(order["id"]), symbol)
            if response.get("status") == "closed":
                return response
        if response.get("status") in ("open", "pending") and response.get("id"):
            await self.exchange.cancel_order(str(response["id"]), symbol)
            response = await self.exchange.fetch_order(str(response["id"]), symbol)
        return response

    async def _emergency_close(self, symbol: str, side: Side, contracts: Decimal, client_id: str, position_id: str | None) -> None:
        """Submit reduce-only market close; critical logging identifies any unresolved exposure."""
        params = self._order_params(self._child_client_id(client_id, "EMERGENCY"), position_side=side, reduce_only=True, position_id=position_id)
        try:
            response = await self._submit_idempotently(symbol, "market", self._exit_side(side), contracts, None, params, params["externalOid"])
            if Decimal(str(response.get("filled") or 0)) <= 0:
                raise RuntimeError("emergency close reported no fill")
        except Exception as exc:
            logger.critical("Emergency market close failed ({}) for {}; manual exchange check required", type(exc).__name__, symbol)
            raise

    async def _matching_exchange_position(self, symbol: str, side: Side) -> dict[str, Any] | None:
        """Find the just-opened side in ccxt's normalized positions response."""
        positions = await self.exchange.fetch_positions([symbol])
        return next((item for item in positions if item.get("symbol") == symbol and item.get("side") == side.value and Decimal(str(item.get("contracts") or 0)) > 0), None)

    async def _cancel_trigger(self, order: dict[str, Any], symbol: str) -> None:
        """Cancel one open trigger order using the inspected CCXT cancel_order method."""
        if order.get("id") is not None:
            await self._cancel_trigger_id(str(order["id"]), symbol)

    async def _cancel_trigger_id(self, order_id: str | None, symbol: str) -> None:
        """Best-effort cancel of a stale stop/target after close or replacement."""
        if not order_id:
            return
        try:
            await self.exchange.cancel_order(order_id, symbol, {"trigger": True})
        except Exception as exc:
            logger.warning("Could not cancel old trigger order ({})", type(exc).__name__)

    def _order_params(self, client_id: str, *, position_side: Side, reduce_only: bool, position_id: str | None = None) -> dict[str, Any]:
        """Build MEXC swap parameters verified in installed ccxt.mexc source."""
        params: dict[str, Any] = {
            "externalOid": client_id,
            "reduceOnly": reduce_only,
            "hedged": False,
            "leverage": self.config.exchange.leverage_cap,
            "marginMode": self.config.exchange.margin_mode,
        }
        if position_id:
            params["positionId"] = position_id
        return params

    @staticmethod
    def _matches_order_id(order: dict[str, Any], client_id: str | None) -> bool:
        """Match both normalized order IDs and MEXC raw externalOid values."""
        if not client_id:
            return False
        info = order.get("info") or {}
        return str(order.get("id") or "") == client_id or str(order.get("clientOrderId") or "") == client_id or str(info.get("externalOid") or "") == client_id

    @staticmethod
    def _child_client_id(parent: str, purpose: str) -> str:
        """Derive a deterministic 32-character exchange-compatible child ID."""
        return hashlib.sha256(f"{parent}:{purpose}".encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def _entry_side(side: Side) -> str:
        """Map long/short exposure to MEXC's unified buy/sell entry side."""
        return "buy" if side == Side.LONG else "sell"

    @staticmethod
    def _exit_side(side: Side) -> str:
        """Map long/short exposure to its reducing unified side."""
        return "sell" if side == Side.LONG else "buy"

    @staticmethod
    def _trigger_direction(side: Side, is_stop: bool) -> str:
        """Choose ascending/descending trigger direction for side-specific protection."""
        if side == Side.LONG:
            return "descending" if is_stop else "ascending"
        return "ascending" if is_stop else "descending"

    @staticmethod
    def _order_fee(order: dict[str, Any]) -> Decimal:
        """Read normalized exchange fee cost, returning zero when not supplied."""
        fee = order.get("fee") or {}
        return Decimal(str(fee.get("cost") or 0))

