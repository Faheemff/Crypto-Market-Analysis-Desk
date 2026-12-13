"""Loopback HTTP/WebSocket server for the multi-chart browser dashboard."""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from multi_chart.service import ChartService, MAX_CHARTS
from multi_chart.backtest import run_backtest


ROOT = Path(__file__).resolve().parent
STATIC_FILES = {"app.js", "chart.js", "style.css"}
CHART_SERVICE_KEY = web.AppKey("chart_service", ChartService)


def create_app(service: ChartService | None = None) -> web.Application:
    """Build the dashboard application; inject a service for offline route tests."""
    charts = service or ChartService()
    app = web.Application(client_max_size=1_048_576)
    app[CHART_SERVICE_KEY] = charts
    app.router.add_get("/", index)
    app.router.add_get("/static/{name}", static_file)
    app.router.add_get("/api/markets", market_list)
    app.router.add_get("/api/charts", chart_list)
    app.router.add_post("/api/charts", chart_add)
    app.router.add_delete("/api/charts/{chart_id}", chart_remove)
    app.router.add_post("/api/charts/{chart_id}/backtest", chart_backtest)
    app.router.add_get("/ws", websocket)
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    return app


async def startup(app: web.Application) -> None:
    service = app[CHART_SERVICE_KEY]
    try:
        await service.initialize()
    except BaseException:
        await service.close()
        raise


async def cleanup(app: web.Application) -> None:
    await app[CHART_SERVICE_KEY].close()


async def index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(ROOT / "static" / "index.html", headers={"Cache-Control": "no-store"})


async def static_file(request: web.Request) -> web.FileResponse:
    name = request.match_info["name"]
    if name not in STATIC_FILES:
        raise web.HTTPNotFound()
    return web.FileResponse(ROOT / "static" / name, headers={"Cache-Control": "no-store"})


async def market_list(request: web.Request) -> web.Response:
    return web.json_response(request.app[CHART_SERVICE_KEY].markets)


async def chart_list(request: web.Request) -> web.Response:
    service: ChartService = request.app[CHART_SERVICE_KEY]
    return web.json_response({"charts": [chart.as_dict() for chart in service.charts.values()], "max_charts": MAX_CHARTS})


async def chart_add(request: web.Request) -> web.Response:
    service: ChartService = request.app[CHART_SERVICE_KEY]
    try:
        payload = await request.json()
        chart = await service.add_chart(payload)
    except (ValueError, TypeError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(chart.as_dict(), status=201)


async def chart_remove(request: web.Request) -> web.Response:
    service: ChartService = request.app[CHART_SERVICE_KEY]
    if not await service.remove_chart(request.match_info["chart_id"]):
        raise web.HTTPNotFound(text="Chart not found")
    return web.json_response({"ok": True})


async def websocket(request: web.Request) -> web.WebSocketResponse:
    service: ChartService = request.app[CHART_SERVICE_KEY]
    socket = web.WebSocketResponse(heartbeat=25, max_msg_size=128_000)
    await socket.prepare(request)
    service.clients.add(socket)
    await socket.send_json({"type": "snapshot", "charts": [chart.as_dict() for chart in service.charts.values()], "max_charts": MAX_CHARTS})
    try:
        async for message in socket:
            if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                break
    finally:
        service.clients.discard(socket)
    return socket


async def chart_backtest(request: web.Request) -> web.Response:
    """Fetch a fresh bounded history and run the shared signal rules off-loop."""
    service: ChartService = request.app[CHART_SERVICE_KEY]
    chart = service.charts.get(request.match_info["chart_id"])
    if chart is None:
        return web.json_response({"error": "Chart not found"}, status=404)
    try:
        settings = await request.json() if request.can_read_body else {}
        fee = float(settings.get("fee_pct_per_side", 0.1))
        slippage = float(settings.get("slippage_bps_per_side", 5.0))
        risk = float(settings.get("risk_pct", 1.0))
        expiry = int(settings.get("expiry_candles", 12))
        starting_equity = float(settings.get("starting_equity", 10_000.0))
        history, _ = await service.feed.fetch_history(chart.symbol, chart.timeframe, limit=500)
        higher, _ = await service.feed.fetch_history(chart.symbol, chart.higher_timeframe, limit=500)
        result = await asyncio.to_thread(
            run_backtest, history, higher, timeframe=chart.timeframe, symbol=chart.symbol,
            fee_pct_per_side=fee, slippage_bps_per_side=slippage, risk_pct=risk,
            expiry_candles=expiry, starting_equity=starting_equity,
        )
    except (TypeError, ValueError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except Exception as exc:
        return web.json_response({"error": f"Backtest data unavailable ({type(exc).__name__})"}, status=502)
    return web.json_response(result)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run public Binance multi-chart dashboard")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("--port must be between 1024 and 65535")
    web.run_app(create_app(), host="127.0.0.1", port=args.port, print=lambda message: print(message))


if __name__ == "__main__":
    main()

