"""Validated domain objects shared by paper, live, and replay paths."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Side(StrEnum):
    LONG = "long"
    SHORT = "short"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class Candle(BaseModel):
    """A closed OHLCV candle with UTC epoch-millisecond open time."""

    model_config = ConfigDict(frozen=True)
    timestamp: int = Field(ge=0)
    open: Decimal = Field(gt=0)
    high: Decimal = Field(gt=0)
    low: Decimal = Field(gt=0)
    close: Decimal = Field(gt=0)
    volume: Decimal = Field(ge=0)
    closed: bool = True

    @model_validator(mode="after")
    def validate_ohlc(self) -> "Candle":
        if not self.closed:
            raise ValueError("strategy candles must be closed")
        if self.high < max(self.open, self.close, self.low):
            raise ValueError("high must be at least open, close, and low")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError("low must be at most open, close, and high")
        return self


class Signal(BaseModel):
    """A rule-based setup; prices must preserve the directional stop/target order."""

    model_config = ConfigDict(frozen=True)
    symbol: str
    side: Side
    entry: Decimal = Field(gt=0)
    stop_loss: Decimal = Field(gt=0)
    take_profit: Decimal = Field(gt=0)
    rr: Decimal = Field(gt=0)
    score: int = Field(ge=0, le=100)
    components: dict[str, int] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)
    created_at: int = Field(default_factory=lambda: int(datetime.now(timezone.utc).timestamp() * 1000))

    @model_validator(mode="after")
    def validate_direction(self) -> "Signal":
        valid = self.stop_loss < self.entry < self.take_profit if self.side == Side.LONG else self.take_profit < self.entry < self.stop_loss
        if not valid:
            raise ValueError(f"invalid {self.side.value} entry/stop/target ordering")
        actual_rr = abs(self.take_profit - self.entry) / abs(self.entry - self.stop_loss)
        if abs(actual_rr - self.rr) > Decimal("0.000001"):
            raise ValueError("rr does not match entry, stop_loss, and take_profit")
        return self


class NoTrade(BaseModel):
    """Explicit rejection returned when setup rules are not satisfied."""

    symbol: str
    reasons: list[str] = Field(min_length=1)
    created_at: int = Field(default_factory=lambda: int(datetime.now(timezone.utc).timestamp() * 1000))


class Order(BaseModel):
    """Exchange-independent order request; quantity is in exchange contracts."""

    model_config = ConfigDict(frozen=True)
    client_order_id: str
    symbol: str
    side: Side
    order_type: OrderType = OrderType.LIMIT
    quantity: Decimal = Field(gt=0)
    entry: Decimal = Field(gt=0)
    stop_loss: Decimal = Field(gt=0)
    take_profit: Decimal = Field(gt=0)

    @model_validator(mode="after")
    def validate_protection(self) -> "Order":
        valid = self.stop_loss < self.entry < self.take_profit if self.side == Side.LONG else self.take_profit < self.entry < self.stop_loss
        if not valid:
            raise ValueError(f"invalid {self.side.value} order protection geometry")
        return self


class ApprovedOrder(Order):
    """Risk-manager-issued capability token required by all executors."""

    approval_id: str
    approved_at: int = Field(default_factory=lambda: int(datetime.now(timezone.utc).timestamp() * 1000))
    risk_amount: Decimal = Field(gt=0)
    base_quantity: Decimal = Field(gt=0)
    contract_size: Decimal = Field(gt=0)
    effective_risk: Decimal = Field(gt=0)


class Position(BaseModel):
    """Open or closed position; every live position must retain its stop loss."""

    id: str
    symbol: str
    side: Side
    quantity: Decimal = Field(gt=0)
    entry: Decimal = Field(gt=0)
    stop_loss: Decimal = Field(gt=0)
    take_profit: Decimal = Field(gt=0)
    opened_at: int
    exit_price: Decimal | None = None
    closed_at: int | None = None
    realized_pnl: Decimal = Decimal("0")
    fees: Decimal = Decimal("0")
    funding: Decimal = Decimal("0")
    margin: Decimal = Decimal("0")
    exchange_position_id: str | None = None
    stop_order_id: str | None = None
    take_profit_order_id: str | None = None

    @field_validator("stop_loss", "take_profit")
    @classmethod
    def positive_protection_prices(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("protective prices must be positive")
        return value

    @model_validator(mode="after")
    def validate_protection(self) -> "Position":
        valid = self.stop_loss < self.entry < self.take_profit if self.side == Side.LONG else self.take_profit < self.entry < self.stop_loss
        if not valid:
            raise ValueError(f"invalid {self.side.value} position protection geometry")
        return self


class Trade(BaseModel):
    """Persistable completed trade summary."""

    trade_id: str
    symbol: str
    side: Side
    quantity: Decimal
    entry: Decimal
    exit: Decimal
    pnl: Decimal
    fees: Decimal
    opened_at: int
    closed_at: int


class ExchangeMarket(BaseModel):
    """Exchange market precision and contract metadata loaded from ccxt."""

    symbol: str
    contract_size: Decimal = Decimal("1")
    amount_step: Decimal | None = None
    min_amount: Decimal | None = None
    min_notional: Decimal | None = None
    price_tick: Decimal | None = None


class FeedSnapshot(BaseModel):
    """Latest bounded market state published to strategy and display."""

    symbol: str
    candles: list[Candle]
    last_price: Decimal | None = None
    updated_at: int | None = None
    stale: bool = True
    order_book: dict[str, Any] | None = None
    trades: list[dict[str, Any]] = Field(default_factory=list)
