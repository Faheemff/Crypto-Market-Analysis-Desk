"""Rule-engine readiness and explicit rejection behavior."""
from decimal import Decimal

from config import load_config
from core.models import Candle, NoTrade
from core.smc.engine import SMCEngine


def test_engine_rejects_before_indicator_warmup() -> None:
    config = load_config("config.yaml")
    engine = SMCEngine(config)
    result = engine.evaluate("BTC/USDT:USDT", [], [], [], None, [], created_at=123)
    assert isinstance(result, NoTrade)
    assert result.reasons == ["indicators_not_ready"]
    assert result.created_at == 123


def test_flat_history_stays_no_trade_after_warmup() -> None:
    config = load_config("config.yaml")
    engine = SMCEngine(config)
    flat = [Candle(timestamp=i * 60_000, open=Decimal(100), high=Decimal(101), low=Decimal(99), close=Decimal(100), volume=Decimal(1)) for i in range(250)]
    result = engine.evaluate("BTC/USDT:USDT", flat, flat, flat, None, [], created_at=250 * 60_000)
    assert isinstance(result, NoTrade)
    assert "entry_structure_ranging" in result.reasons
