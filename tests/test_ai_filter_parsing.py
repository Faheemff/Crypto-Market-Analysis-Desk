"""Strict AI JSON parsing, safety gates, timeouts, caching, and rate limits."""
import asyncio
import json
from decimal import Decimal

import pytest

from config import AIConfig
from core.ai_filter import AIFilter
from core.models import Side, Signal


def signal(side: Side = Side.LONG) -> Signal:
    return Signal(symbol="BTC/USDT:USDT", side=side, entry=Decimal("100"), stop_loss=Decimal("90") if side == Side.LONG else Decimal("110"), take_profit=Decimal("120") if side == Side.LONG else Decimal("80"), rr=Decimal("2"), score=90)


def response(action="BUY", confidence=80, risk="LOW", **updates):
    payload = {"action": action, "confidence": confidence, "entry": 100, "stop_loss": 90, "take_profit": 120, "risk": risk, "reason": "validates existing setup"}
    payload.update(updates)
    return json.dumps(payload)


@pytest.mark.asyncio
async def test_valid_response_confirms_without_changing_signal_prices() -> None:
    original = signal()
    sent = []

    async def request(prompt):
        sent.append(prompt)
        return response(entry=105, stop_loss=99, take_profit=106)

    result = await AIFilter(AIConfig(enabled=True, model="configured-model", min_confidence=65), request=request).filter_signal(original, {"last30_candles": [[1, 2, 3]], "api_key": "never-send-this"})
    assert result.allowed and result.reason == "ai_confirmed"
    assert result.response is not None and result.response.entry == Decimal("105")
    assert original.entry == Decimal("100") and original.stop_loss == Decimal("90") and original.take_profit == Decimal("120")
    assert "never-send-this" not in sent[0] and "api_key" not in sent[0]


@pytest.mark.asyncio
async def test_invalid_json_and_fenced_json() -> None:
    bad = AIFilter(AIConfig(enabled=True, model="model"), request=lambda _prompt: _async_return("not json"))
    rejected = await bad.filter_signal(signal(), {})
    assert not rejected.allowed and rejected.reason.startswith("ai_failure:")

    fenced = AIFilter(AIConfig(enabled=True, model="model"), request=lambda _prompt: _async_return("```json\n" + response() + "\n```"))
    accepted = await fenced.filter_signal(signal(), {})
    assert accepted.allowed


@pytest.mark.asyncio
async def test_wrong_side_low_confidence_and_high_risk_reject() -> None:
    for raw, expected in ((response(action="SELL"), "ai_action_mismatch"), (response(confidence=20), "ai_confidence_below_minimum"), (response(risk="HIGH"), "ai_risk_high")):
        ai_filter = AIFilter(AIConfig(enabled=True, model="model", min_confidence=65), request=lambda _prompt, raw=raw: _async_return(raw))
        result = await ai_filter.filter_signal(signal(), {})
        assert not result.allowed and result.reason == expected


@pytest.mark.asyncio
async def test_timeout_rate_limit_and_signal_hash_cache() -> None:
    async def slow(_prompt):
        await asyncio.sleep(0.05)
        return response()

    timed = await AIFilter(AIConfig(enabled=True, model="model", timeout_sec=0.001), request=slow).filter_signal(signal(), {})
    assert not timed.allowed and timed.reason == "ai_timeout"

    calls = 0

    async def once(_prompt):
        nonlocal calls
        calls += 1
        return response()

    cached_filter = AIFilter(AIConfig(enabled=True, model="model", max_calls_per_minute=1), request=once)
    assert (await cached_filter.filter_signal(signal(), {})).allowed
    assert (await cached_filter.filter_signal(signal(), {"different": "snapshot"})).allowed
    assert calls == 1
    rate_limited = await cached_filter.filter_signal(signal(Side.SHORT), {})
    assert not rate_limited.allowed and rate_limited.reason == "ai_rate_limit_exceeded"


@pytest.mark.asyncio
async def test_disabled_filter_does_not_call_provider() -> None:
    def fail(_prompt):
        raise AssertionError("disabled AI must not be called")

    result = await AIFilter(AIConfig(enabled=False), request=fail).filter_signal(signal(), {})
    assert result.allowed and result.reason == "ai_disabled"


async def _async_return(value: str) -> str:
    return value
