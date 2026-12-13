"""Optional strict-JSON AI confirmation layer that cannot create or weaken trades."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Awaitable, Callable, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from config import AIConfig
from core.models import Side, Signal


class AIResponse(BaseModel):
    """Strict model response; suggested prices are informational and never applied."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["BUY", "SELL", "WAIT"]
    confidence: int = Field(ge=0, le=100)
    entry: Decimal = Field(gt=0)
    stop_loss: Decimal = Field(gt=0)
    take_profit: Decimal = Field(gt=0)
    risk: Literal["LOW", "MEDIUM", "HIGH"]
    reason: str = Field(min_length=1, max_length=1000)


@dataclass(frozen=True)
class AIFilterResult:
    """Whether an existing rule signal passes AI confirmation and why."""

    allowed: bool
    response: AIResponse | None
    reason: str


RequestFunction = Callable[[str], Awaitable[str]]


class AIFilter:
    """Rate-limit and cache optional confirmation; failure always results in WAIT."""

    _SECRET_KEY_PARTS = ("secret", "apikey", "api_key", "authorization", "token", "password", "credential")

    def __init__(self, config: AIConfig, *, api_key: str | None = None, request: RequestFunction | None = None) -> None:
        self.config = config
        self.api_key = api_key
        self.request = request
        self._client: Any | None = None
        self._cache: dict[str, AIResponse] = {}
        self._calls: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def filter_signal(self, signal: Signal, snapshot: dict[str, Any]) -> AIFilterResult:
        """Confirm or reject one rule-generated signal without modifying its prices."""
        if not self.config.enabled:
            return AIFilterResult(True, None, "ai_disabled")
        signal_hash = self._signal_hash(signal)
        cached = self._cache.get(signal_hash)
        if cached is not None:
            return self._decide(signal, cached)
        if not self.config.model.strip():
            return self._wait("ai_model_missing")
        if not self.request and not self.api_key:
            return self._wait("ai_api_key_missing")
        allowed = await self._allow_call()
        if not allowed:
            return self._wait("ai_rate_limit_exceeded")
        prompt = self._make_prompt(signal, snapshot)
        try:
            raw = await asyncio.wait_for(self._send(prompt), timeout=self.config.timeout_sec)
            response = AIResponse.model_validate_json(self._strip_fences(raw))
        except asyncio.TimeoutError:
            logger.warning("AI confirmation timed out")
            return self._wait("ai_timeout")
        except Exception as exc:
            logger.warning("AI confirmation failed ({})", type(exc).__name__)
            return self._wait(f"ai_failure:{type(exc).__name__}")
        self._cache[signal_hash] = response
        return self._decide(signal, response)

    def _decide(self, signal: Signal, response: AIResponse) -> AIFilterResult:
        """Require direction, confidence, and non-high risk; keep original signal levels."""
        expected = "BUY" if signal.side == Side.LONG else "SELL"
        if response.action != expected:
            return AIFilterResult(False, response, "ai_action_mismatch")
        if response.confidence < self.config.min_confidence:
            return AIFilterResult(False, response, "ai_confidence_below_minimum")
        if response.risk == "HIGH":
            return AIFilterResult(False, response, "ai_risk_high")
        return AIFilterResult(True, response, "ai_confirmed")

    def _wait(self, reason: str) -> AIFilterResult:
        """Create a fail-closed WAIT result and log only the reason category."""
        logger.warning("AI confirmation returned WAIT ({})", reason)
        return AIFilterResult(False, None, reason)

    async def _allow_call(self) -> bool:
        """Enforce the configured rolling one-minute request limit."""
        async with self._lock:
            now = time.monotonic()
            while self._calls and now - self._calls[0] >= 60:
                self._calls.popleft()
            if len(self._calls) >= self.config.max_calls_per_minute:
                return False
            self._calls.append(now)
            return True

    async def _send(self, prompt: str) -> str:
        """Call an injected async test client or lazily imported Anthropic client."""
        if self.request is not None:
            return await self.request(prompt)
        if self._client is None:
            import anthropic

            self._client = anthropic.AsyncAnthropic(api_key=self.api_key)
        response = await self._client.messages.create(
            model=self.config.model,
            max_tokens=500,
            system="Return only the requested JSON object. Never create or modify a trade.",
            messages=[{"role": "user", "content": prompt}],
        )
        content = next((item.text for item in response.content if getattr(item, "type", None) == "text"), None)
        if not isinstance(content, str):
            raise ValueError("AI response did not contain a text block")
        return content

    async def close(self) -> None:
        """Close the lazily created API client if the SDK exposes async close."""
        if self._client is not None:
            close = getattr(self._client, "close", None)
            if close is not None:
                await close()
            self._client = None

    @classmethod
    def _make_prompt(cls, signal: Signal, snapshot: dict[str, Any]) -> str:
        """Build compact deterministic JSON and remove any secret-like input keys."""
        sanitized = cls._without_secrets(snapshot)
        payload = {
            "signal": {
                "symbol": signal.symbol,
                "side": signal.side.value,
                "entry": str(signal.entry),
                "stop_loss": str(signal.stop_loss),
                "take_profit": str(signal.take_profit),
                "rr": str(signal.rr),
                "score": signal.score,
                "reasons": signal.reasons,
            },
            "market_snapshot": sanitized,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)

    @classmethod
    def _without_secrets(cls, value: Any) -> Any:
        """Recursively omit credentials from dicts and lists before prompt encoding."""
        if isinstance(value, dict):
            return {
                key: cls._without_secrets(item)
                for key, item in value.items()
                if not any(part in str(key).lower().replace("-", "_") for part in cls._SECRET_KEY_PARTS)
            }
        if isinstance(value, list):
            return [cls._without_secrets(item) for item in value]
        if isinstance(value, tuple):
            return [cls._without_secrets(item) for item in value]
        return value

    @staticmethod
    def _signal_hash(signal: Signal) -> str:
        """Hash signal content for caching; creation time does not change its setup."""
        payload = signal.model_dump(mode="json")
        payload.pop("created_at", None)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _strip_fences(raw: str) -> str:
        """Remove one optional markdown JSON fence before strict schema parsing."""
        value = raw.strip()
        match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", value, flags=re.IGNORECASE | re.DOTALL)
        return match.group(1).strip() if match else value
