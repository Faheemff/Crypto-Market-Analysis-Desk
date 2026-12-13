"""CLI safeguards, date parsing, and non-submitting live order validation."""
from __future__ import annotations

from decimal import Decimal, ROUND_DOWN
from datetime import datetime, timezone

import ccxt
import pytest

from config import Secrets, load_config
from core.executor import LiveExecutor
from core.models import ApprovedOrder, OrderType, Side
from core.risk_manager import RiskManager
from main import parse_utc_date_range, redact_secrets, validate_live_safeguards


def test_live_mode_requires_all_safeguards_and_exact_confirmation() -> None:
    config = load_config("config.yaml")
    secrets = Secrets(mexc_api_key="test-key", mexc_api_secret="test-secret")
    live_config = config.model_copy(update={"mode_defaults": config.mode_defaults.model_copy(update={"live_confirmed": True})})

    with pytest.raises(ValueError, match="live_confirmed"):
        validate_live_safeguards("live", config, secrets, is_interactive=True)
    with pytest.raises(ValueError, match="interactive terminal"):
        validate_live_safeguards("live", live_config, secrets, is_interactive=False)
    with pytest.raises(ValueError, match="API_KEY"):
        validate_live_safeguards("live", live_config, Secrets(), is_interactive=True)
    with pytest.raises(ValueError, match="did not match"):
        validate_live_safeguards("live", live_config, secrets, confirm_reader=lambda _prompt: "yes", is_interactive=True)

    validate_live_safeguards("live", live_config, secrets, confirm_reader=lambda _prompt: "I UNDERSTAND THE RISK", is_interactive=True)
    validate_live_safeguards("paper", config, Secrets(), is_interactive=False)


def test_backtest_utc_dates_are_inclusive_and_invalid_ranges_fail() -> None:
    start, end = parse_utc_date_range("2026-01-01", "2026-01-02")
    assert start == int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    assert end == int(datetime(2026, 1, 3, tzinfo=timezone.utc).timestamp() * 1000)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_utc_date_range("01/01/2026", "2026-01-02")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_utc_date_range("20260101", "2026-01-02")
    with pytest.raises(ValueError, match="on or after"):
        parse_utc_date_range("2026-01-03", "2026-01-02")


def test_cli_error_redacts_credential_values() -> None:
    secrets = Secrets(mexc_api_key="mexc-key-private-value", anthropic_api_key="anthropic-private-value")
    message = "request failed with mexc-key-private-value and anthropic-private-value"

    safe = redact_secrets(message, secrets)

    assert "mexc-key-private-value" not in safe
    assert "anthropic-private-value" not in safe
    assert safe.count("[REDACTED]") == 2


class DryCheckExchange:
    """CCXT-shaped local fake proving dry-check never submits an order."""

    def __init__(self, *, formatted_amount: str = "100") -> None:
        self.formatted_amount = formatted_amount
        self.create_order_calls = 0

    def market(self, _symbol: str) -> dict:
        return {
            "id": "BTC_USDT",
            "contractSize": 0.01,
            "limits": {"amount": {"min": 1}, "cost": {"min": 5}},
        }

    def amount_to_precision(self, _symbol: str, _amount: str) -> str:
        return self.formatted_amount

    def price_to_precision(self, _symbol: str, price: str) -> str:
        return str(Decimal(price).quantize(Decimal("0.01"), rounding=ROUND_DOWN))

    async def create_order(self, *_args, **_kwargs) -> dict:
        self.create_order_calls += 1
        raise AssertionError("dry-check must never submit an exchange order")


class ExistingFilledOrderExchange(DryCheckExchange):
    """Fake MEXC external-ID route returning an order that filled before retry."""

    def __init__(self) -> None:
        super().__init__()
        self.lookup_calls = 0

    async def fetch_open_orders(self, _symbol: str, *, params: dict) -> list[dict]:
        assert params == {}
        return []

    async def contractPrivateGetOrderExternalSymbolExternalOid(self, params: dict) -> dict:
        self.lookup_calls += 1
        assert params == {"symbol": "BTC_USDT", "external_oid": "retry-id"}
        return {"data": {"orderId": "123", "externalOid": "retry-id", "state": "3"}}

    def parse_order(self, raw: dict, _market: dict) -> dict:
        return {"id": raw["orderId"], "clientOrderId": raw["externalOid"], "status": "closed", "info": raw}

    async def create_order(self, *_args, **_kwargs) -> dict:
        self.create_order_calls += 1
        return {"id": "duplicate"}


class NewOrderExchange(ExistingFilledOrderExchange):
    async def contractPrivateGetOrderExternalSymbolExternalOid(self, _params: dict) -> dict:
        raise ccxt.ExchangeError("mexc code 2040: Order does not exist")

    async def create_order(self, *_args, **_kwargs) -> dict:
        self.create_order_calls += 1
        return {"id": "first-submission"}


class ShutdownExchange(DryCheckExchange):
    def __init__(self) -> None:
        super().__init__()
        self.regular = [
            {"id": "bot-entry", "clientOrderId": "known-parent", "info": {}},
            {"id": "manual-entry", "clientOrderId": "manual-id", "info": {}},
        ]
        bot_stop = LiveExecutor._child_client_id("known-parent", "SL")
        self.triggers = [
            {"id": "bot-stop", "clientOrderId": bot_stop, "info": {}},
            {"id": "manual-stop", "clientOrderId": "manual-trigger", "info": {}},
        ]
        self.cancelled: list[tuple[str, dict]] = []

    async def fetch_open_orders(self, _symbol: str, *, params: dict) -> list[dict]:
        return list(self.triggers if params.get("trigger") else self.regular)

    async def cancel_order(self, order_id: str, _symbol: str, params: dict) -> dict:
        self.cancelled.append((order_id, params))
        orders = self.triggers if params.get("trigger") else self.regular
        orders[:] = [item for item in orders if item["id"] != order_id]
        return {"id": order_id, "status": "canceled"}

    async def fetch_positions(self, _symbols: list[str]) -> list[dict]:
        return []


def sample_order() -> ApprovedOrder:
    return ApprovedOrder(
        client_order_id="dry-check-id",
        symbol="BTC/USDT:USDT",
        side=Side.LONG,
        order_type=OrderType.LIMIT,
        quantity=Decimal("100"),
        entry=Decimal("100"),
        stop_loss=Decimal("90"),
        take_profit=Decimal("120"),
        approval_id="approved-by-risk",
        risk_amount=Decimal("10"),
        base_quantity=Decimal("1"),
        contract_size=Decimal("0.01"),
        effective_risk=Decimal("10"),
    )


@pytest.mark.asyncio
async def test_live_dry_check_validates_precision_contract_size_and_minimums() -> None:
    config = load_config("config.yaml")
    exchange = DryCheckExchange()
    executor = LiveExecutor(exchange, config, RiskManager(config), dry_check=True)

    checked = executor.dry_check_order(sample_order())

    assert checked["amount"] == Decimal("100")
    assert checked["notional"] == Decimal("100")
    with pytest.raises(RuntimeError, match="dry-check mode"):
        await executor.open_position(sample_order())
    assert exchange.create_order_calls == 0


def test_live_dry_check_rejects_quantity_conversion_mismatch() -> None:
    config = load_config("config.yaml")
    executor = LiveExecutor(DryCheckExchange(formatted_amount="99"), config, RiskManager(config), dry_check=True)
    with pytest.raises(ValueError, match="conversion_mismatch"):
        executor.dry_check_order(sample_order())


@pytest.mark.asyncio
async def test_live_retry_reuses_filled_exchange_order_by_external_client_id() -> None:
    config = load_config("config.yaml")
    exchange = ExistingFilledOrderExchange()
    executor = LiveExecutor(exchange, config, RiskManager(config), dry_check=False)

    found = await executor._submit_idempotently(
        "BTC/USDT:USDT", "market", "buy", Decimal("100"), None,
        {"externalOid": "retry-id"}, "retry-id",
    )

    assert found["id"] == "123" and found["status"] == "closed"
    assert exchange.lookup_calls == 1
    assert exchange.create_order_calls == 0


@pytest.mark.asyncio
async def test_live_external_id_not_found_allows_initial_order_submission() -> None:
    config = load_config("config.yaml")
    exchange = NewOrderExchange()
    executor = LiveExecutor(exchange, config, RiskManager(config), dry_check=False)

    found = await executor._submit_idempotently(
        "BTC/USDT:USDT", "market", "buy", Decimal("100"), None,
        {"externalOid": "new-id"}, "new-id",
    )

    assert found["id"] == "first-submission"
    assert exchange.create_order_calls == 1


@pytest.mark.asyncio
async def test_live_shutdown_cancels_only_bot_orders_and_orphan_triggers() -> None:
    config = load_config("config.yaml")
    exchange = ShutdownExchange()
    executor = LiveExecutor(exchange, config, RiskManager(config), dry_check=False)
    executor._processed_client_ids.add("known-parent")

    await executor.close_all_positions("kill_switch")

    assert {order_id for order_id, _params in exchange.cancelled} == {"bot-entry", "bot-stop"}
    assert [order["id"] for order in exchange.regular] == ["manual-entry"]
    assert [order["id"] for order in exchange.triggers] == ["manual-stop"]
