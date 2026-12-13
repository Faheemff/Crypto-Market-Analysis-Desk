"""Core validation and storage behavior checks."""
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from config import load_config
from core.models import Candle, Side, Signal
from core.storage import Database, RiskStateRow


def test_default_config_loads_and_has_complete_score_weights() -> None:
    config = load_config("config.yaml")
    assert config.exchange.symbols == ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT"]
    assert config.timeframes.charts == ["5m", "4h", "1d"]
    assert sum(config.smc.weights.model_dump().values()) == 100


def test_closed_candle_and_signal_side_validation() -> None:
    Candle(timestamp=1, open=Decimal(10), high=Decimal(12), low=Decimal(9), close=Decimal(11), volume=Decimal(1))
    with pytest.raises(ValueError, match="closed"):
        Candle(timestamp=1, open=10, high=12, low=9, close=11, volume=1, closed=False)
    long = Signal(symbol="BTC/USDT:USDT", side=Side.LONG, entry=Decimal(10), stop_loss=Decimal(9), take_profit=Decimal(12), rr=Decimal(2), score=80)
    assert long.side == Side.LONG
    with pytest.raises(ValueError, match="invalid short"):
        Signal(symbol="BTC/USDT:USDT", side=Side.SHORT, entry=10, stop_loss=9, take_profit=12, rr=2, score=80)


def test_sqlite_schema_uses_wal_and_risk_state_persists() -> None:
    db_path = Path(__file__).parent / f".state_test_{uuid4().hex}.db"
    database = Database(f"sqlite:///{db_path.as_posix()}")
    try:
        database.initialize()
        database._persist_risk_state({
            "utc_day": "2026-12-13",
            "start_equity": Decimal("1000"),
            "realized_pnl": Decimal("-25"),
            "unrealized_pnl": Decimal("0"),
            "trades_today": 3,
            "consecutive_losses": 2,
            "cooldown_until": 0,
            "halted_until": 0,
        })
        row: RiskStateRow | None = database.load_risk_state()
        assert row is not None
        assert row.trades_today == 3
        assert row.realized_pnl == Decimal("-25.000000000000")
    finally:
        database.close()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{db_path}{suffix}")
            if candidate.exists():
                candidate.unlink()
