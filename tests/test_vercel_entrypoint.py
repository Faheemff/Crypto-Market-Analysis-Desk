"""Smoke tests for the ASGI entry point used by Vercel."""
from __future__ import annotations

import asyncio
import json

from main import app as exported_app
from vercel_app import app


def request(path: str, *, method: str = "GET", query: str = "") -> tuple[int, bytes, dict[bytes, bytes]]:
    messages: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        messages.append(message)

    async def run() -> None:
        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": method,
                "scheme": "https",
                "path": path,
                "raw_path": path.encode(),
                "query_string": query.encode(),
                "headers": [],
                "server": ("test", 443),
                "client": ("127.0.0.1", 12345),
            },
            receive,
            send,
        )

    asyncio.run(run())
    start = next(message for message in messages if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    return start["status"], body, dict(start["headers"])


def test_main_exports_the_vercel_asgi_app() -> None:
    assert exported_app is app


def test_dashboard_html_is_served() -> None:
    status, body, headers = request("/")
    assert status == 200
    assert b"Market Analysis Desk" in body
    assert headers[b"content-type"].startswith(b"text/html")


def test_deployment_status_explains_chart_only_mode() -> None:
    status, body, _ = request("/api/status")
    assert status == 200
    payload = json.loads(body)
    assert payload["deployment_mode"] == "vercel-chart-only"
    assert payload["signal_feed_available"] is False


def test_chart_api_validates_bad_history_limit_without_network() -> None:
    status, body, _ = request("/api/charts/candles", query="source=binance-usdm&symbol=BTCUSDT&timeframe=1m&limit=nope")
    assert status == 400
    assert "integer" in json.loads(body)["error"]


def test_unknown_route_and_method_return_http_errors() -> None:
    assert request("/missing")[0] == 404
    assert request("/", method="POST")[0] == 405
