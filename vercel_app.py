"""ASGI entry point for Vercel's read-only market-chart deployment."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from core.chart_sources import ChartSourceError, ChartSources


_HTML_PATH = Path(__file__).with_name("core") / "web" / "index.html"
_CHART_SOURCES = ChartSources()


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


async def _respond(send, status: int, body: bytes, content_type: str) -> None:
    headers = [
        (b"content-type", content_type.encode("ascii")),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def app(scope, receive, send) -> None:
    """Serve the dashboard and chart-data API through a Vercel-compatible ASGI app.

    Vercel serves read-only market charts here. The continuously running MEXC
    strategy worker is separate and is not started by a serverless request.
    """
    if scope.get("type") == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await _CHART_SOURCES.close()
                await send({"type": "lifespan.shutdown.complete"})
                return

    if scope.get("type") == "websocket":
        await receive()
        await send({"type": "websocket.close", "code": 1013})
        return

    if scope.get("type") != "http":
        return

    if scope.get("method") != "GET":
        await _respond(send, 405, _json_bytes({"error": "Only GET requests are supported."}), "application/json; charset=utf-8")
        return

    path = scope.get("path", "/")
    if path == "/":
        try:
            body = _HTML_PATH.read_bytes()
        except OSError:
            await _respond(send, 503, b"Dashboard HTML is missing.", "text/plain; charset=utf-8")
            return
        await _respond(send, 200, body, "text/html; charset=utf-8")
        return

    if path == "/api/status":
        status_payload = {
            "deployment_mode": "vercel-chart-only",
            "signal_feed_available": False,
            "message": "Live exchange charts are available. The MEXC strategy signal feed runs with the local bot process.",
        }
        await _respond(send, 200, _json_bytes(status_payload), "application/json; charset=utf-8")
        return

    query_bytes = scope.get("query_string", b"")
    query = {key: values[-1] for key, values in parse_qs(query_bytes.decode("ascii", "replace")).items() if values}
    try:
        if path == "/api/charts/catalog":
            payload = await _CHART_SOURCES.catalog(query.get("source", ""), force=query.get("refresh") == "1")
        elif path == "/api/charts/candles":
            try:
                limit = int(query.get("limit", "500"))
            except ValueError:
                await _respond(send, 400, _json_bytes({"error": "Chart history limit must be an integer."}), "application/json; charset=utf-8")
                return
            payload = await _CHART_SOURCES.candles(
                query.get("source", ""), query.get("symbol", ""), query.get("timeframe", "1m"), limit,
            )
        else:
            await _respond(send, 404, _json_bytes({"error": "Not found."}), "application/json; charset=utf-8")
            return
    except ChartSourceError as exc:
        await _respond(send, exc.status, _json_bytes({"error": str(exc)}), "application/json; charset=utf-8")
        return
    except Exception as exc:
        await _respond(send, 502, _json_bytes({"error": f"Chart data request failed: {type(exc).__name__}"}), "application/json; charset=utf-8")
        return

    await _respond(send, 200, _json_bytes(payload), "application/json; charset=utf-8")
