"""SQLite persistence using SQLAlchemy and WAL mode."""
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Iterator

from sqlalchemy import Integer, Numeric, String, Text, create_engine, event, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


class Base(DeclarativeBase):
    """Declarative base for the bot's migration-free SQLite schema."""


class TradeRow(Base):
    __tablename__ = "trades"
    trade_id: Mapped[str] = mapped_column(String, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, index=True)
    side: Mapped[str] = mapped_column(String)
    quantity: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    entry: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    exit: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    pnl: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    fees: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    opened_at: Mapped[int] = mapped_column(Integer)
    closed_at: Mapped[int] = mapped_column(Integer)


class PositionRow(Base):
    __tablename__ = "positions"
    position_id: Mapped[str] = mapped_column(String, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, index=True)
    side: Mapped[str] = mapped_column(String)
    quantity: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    entry: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    stop_loss: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    take_profit: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    opened_at: Mapped[int] = mapped_column(Integer)
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(30, 12), nullable=True)
    closed_at: Mapped[int | None] = mapped_column(Integer, nullable=True)
    realized_pnl: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    fees: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    funding: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    margin: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    exchange_position_id: Mapped[str | None] = mapped_column(String, nullable=True)
    stop_order_id: Mapped[str | None] = mapped_column(String, nullable=True)
    take_profit_order_id: Mapped[str | None] = mapped_column(String, nullable=True)


class SignalRow(Base):
    __tablename__ = "signals"
    signal_id: Mapped[str] = mapped_column(String, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, index=True)
    status: Mapped[str] = mapped_column(String)
    side: Mapped[str | None] = mapped_column(String, nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer, index=True)


class OrderRow(Base):
    __tablename__ = "orders"
    client_order_id: Mapped[str] = mapped_column(String, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, index=True)
    status: Mapped[str] = mapped_column(String)
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer, index=True)


class EquitySnapshotRow(Base):
    __tablename__ = "equity_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[int] = mapped_column(Integer, index=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    equity: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    unrealized_pnl: Mapped[Decimal] = mapped_column(Numeric(30, 12))


class RiskStateRow(Base):
    __tablename__ = "risk_state"
    state_key: Mapped[str] = mapped_column(String, primary_key=True, default="global")
    utc_day: Mapped[str] = mapped_column(String)
    start_equity: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    realized_pnl: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    unrealized_pnl: Mapped[Decimal] = mapped_column(Numeric(30, 12))
    trades_today: Mapped[int] = mapped_column(Integer)
    consecutive_losses: Mapped[int] = mapped_column(Integer)
    cooldown_until: Mapped[int] = mapped_column(Integer)
    halted_until: Mapped[int] = mapped_column(Integer)
    payload: Mapped[str] = mapped_column(Text, default="{}")


class ErrorRow(Base):
    __tablename__ = "errors"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[int] = mapped_column(Integer, index=True)
    category: Mapped[str] = mapped_column(String)
    message: Mapped[str] = mapped_column(Text)


class Database:
    """Owns one SQLAlchemy engine and provides short async off-loop operations."""

    def __init__(self, url: str) -> None:
        self.engine = create_engine(url, future=True)
        if url.startswith("sqlite:"):
            @event.listens_for(self.engine, "connect")
            def enable_wal(connection: Any, _record: Any) -> None:
                cursor = connection.cursor()
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    def initialize(self) -> None:
        """Create all schema tables without requiring migration tooling."""
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Yield a transaction-scoped session that commits or rolls back."""
        with self._sessions() as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    async def persist_signal(self, signal_id: str, symbol: str, status: str, side: str | None, score: int | None, payload: dict[str, Any], created_at: int) -> None:
        """Persist accepted or rejected signal data without blocking the event loop."""
        await asyncio.to_thread(self._persist_signal, signal_id, symbol, status, side, score, payload, created_at)

    def _persist_signal(self, signal_id: str, symbol: str, status: str, side: str | None, score: int | None, payload: dict[str, Any], created_at: int) -> None:
        with self.session() as session:
            session.merge(SignalRow(signal_id=signal_id, symbol=symbol, status=status, side=side, score=score, payload=json.dumps(payload, default=str), created_at=created_at))

    async def persist_position(self, position: Any) -> None:
        """Upsert open or closed position state without blocking the event loop."""
        await asyncio.to_thread(self._persist_position, position)

    def _persist_position(self, position: Any) -> None:
        with self.session() as session:
            session.merge(PositionRow(
                position_id=position.id,
                symbol=position.symbol,
                side=position.side.value,
                quantity=position.quantity,
                entry=position.entry,
                stop_loss=position.stop_loss,
                take_profit=position.take_profit,
                opened_at=position.opened_at,
                exit_price=position.exit_price,
                closed_at=position.closed_at,
                realized_pnl=position.realized_pnl,
                fees=position.fees,
                funding=position.funding,
                margin=position.margin,
                exchange_position_id=position.exchange_position_id,
                stop_order_id=position.stop_order_id,
                take_profit_order_id=position.take_profit_order_id,
            ))

    def load_open_positions(self) -> list[Any]:
        """Restore all simulator positions that remain open, including their stops."""
        from core.models import Position, Side

        with self.session() as session:
            rows = session.scalars(select(PositionRow).where(PositionRow.closed_at.is_(None))).all()
            return [Position(
                id=row.position_id,
                symbol=row.symbol,
                side=Side(row.side),
                quantity=row.quantity,
                entry=row.entry,
                stop_loss=row.stop_loss,
                take_profit=row.take_profit,
                opened_at=row.opened_at,
                exit_price=row.exit_price,
                closed_at=row.closed_at,
                realized_pnl=row.realized_pnl,
                fees=row.fees,
                funding=row.funding,
                margin=row.margin,
                exchange_position_id=row.exchange_position_id,
                stop_order_id=row.stop_order_id,
                take_profit_order_id=row.take_profit_order_id,
            ) for row in rows]

    async def persist_trade(self, trade: Any) -> None:
        """Upsert one completed trade without blocking the event loop."""
        await asyncio.to_thread(self._persist_trade, trade)

    async def persist_order(self, client_order_id: str, symbol: str, status: str, payload: dict[str, Any], created_at: int) -> None:
        """Upsert exchange-independent order lifecycle state."""
        await asyncio.to_thread(self._persist_order, client_order_id, symbol, status, payload, created_at)

    def _persist_order(self, client_order_id: str, symbol: str, status: str, payload: dict[str, Any], created_at: int) -> None:
        with self.session() as session:
            session.merge(OrderRow(client_order_id=client_order_id, symbol=symbol, status=status, payload=json.dumps(payload, default=str), created_at=created_at))

    def _persist_trade(self, trade: Any) -> None:
        with self.session() as session:
            session.merge(TradeRow(
                trade_id=trade.trade_id,
                symbol=trade.symbol,
                side=trade.side.value,
                quantity=trade.quantity,
                entry=trade.entry,
                exit=trade.exit,
                pnl=trade.pnl,
                fees=trade.fees,
                opened_at=trade.opened_at,
                closed_at=trade.closed_at,
            ))

    async def persist_equity_snapshot(self, timestamp: int, balance: Decimal, equity: Decimal, unrealized_pnl: Decimal) -> None:
        """Append a quote-balance snapshot without blocking the event loop."""
        await asyncio.to_thread(self._persist_equity_snapshot, timestamp, balance, equity, unrealized_pnl)

    def _persist_equity_snapshot(self, timestamp: int, balance: Decimal, equity: Decimal, unrealized_pnl: Decimal) -> None:
        with self.session() as session:
            session.add(EquitySnapshotRow(timestamp=timestamp, balance=balance, equity=equity, unrealized_pnl=unrealized_pnl))

    def load_latest_equity_snapshot(self) -> EquitySnapshotRow | None:
        """Read the latest stored balance for paper-account restart recovery."""
        with self.session() as session:
            return session.scalar(select(EquitySnapshotRow).order_by(EquitySnapshotRow.timestamp.desc(), EquitySnapshotRow.id.desc()).limit(1))

    def load_order_ids(self) -> set[str]:
        """Load persisted client IDs so live retries remain idempotent after restart."""
        with self.session() as session:
            return set(session.scalars(select(OrderRow.client_order_id)).all())

    async def persist_risk_state(self, **state: Any) -> None:
        """Upsert restart-persistent risk counters without blocking the event loop."""
        await asyncio.to_thread(self._persist_risk_state, state)

    def _persist_risk_state(self, state: dict[str, Any]) -> None:
        with self.session() as session:
            session.merge(RiskStateRow(state_key="global", payload="{}", **state))

    def load_risk_state(self) -> RiskStateRow | None:
        """Read the persistent global risk state, if it has been saved."""
        with self.session() as session:
            return session.scalar(select(RiskStateRow).where(RiskStateRow.state_key == "global"))

    def close(self) -> None:
        """Dispose of pooled SQLite connections."""
        self.engine.dispose()
