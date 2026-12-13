"""Loopback-only aiohttp server for the live browser dashboard."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from core.chart_sources import ChartSourceError, ChartSources


class WebDashboard:
    """Serve a local HTML dashboard and broadcast JSON snapshots over WebSocket."""

    def __init__(self, port: int = 8765, chart_sources: ChartSources | None = None) -> None:
        if not 1024 <= port <= 65535:
            raise ValueError("dashboard port must be between 1024 and 65535")
        self.port = port
        self.chart_sources = chart_sources or ChartSources()
        self._html_path = Path(__file__).with_name("web") / "index.html"
        self._clients: set[web.WebSocketResponse] = set()
        self._latest: dict[str, Any] | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self.application = web.Application(client_max_size=1_048_576)
        self.application.router.add_get("/", self._index)
        self.application.router.add_get("/ws", self._websocket)
        self.application.router.add_get("/api/charts/catalog", self._chart_catalog)
        self.application.router.add_get("/api/charts/candles", self._chart_candles)

    @property
    def url(self) -> str:
        """Return the local-only URL users can open in their browser."""
        return f"http://127.0.0.1:{self.port}/"

    async def start(self) -> str:
        """Bind only to localhost so other computers cannot reach the dashboard."""
        if self._runner is not None:
            return self.url
        self._runner = web.AppRunner(self.application, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host="127.0.0.1", port=self.port)
        await self._site.start()
        return self.url

    async def publish(self, state: dict[str, Any]) -> None:
        """Keep the latest snapshot and send it to every connected browser client."""
        self._latest = state
        disconnected: list[web.WebSocketResponse] = []
        for client in tuple(self._clients):
            try:
                await client.send_json(state)
            except (ConnectionError, RuntimeError):
                disconnected.append(client)
        for client in disconnected:
            self._clients.discard(client)

    async def stop(self) -> None:
        """Close websocket clients and release the loopback listener cleanly."""
        for client in tuple(self._clients):
            await client.close(code=web.WSCloseCode.GOING_AWAY, message=b"dashboard stopped")
        self._clients.clear()
        if self._runner is not None:
            await self._runner.cleanup()
        await self.chart_sources.close()
        self._site = None
        self._runner = None

    async def _index(self, _request: web.Request) -> web.FileResponse:
        """Serve the bundled single-page dashboard without external assets."""
        if not self._html_path.is_file():
            raise web.HTTPServiceUnavailable(text="Dashboard HTML is missing")
        response = web.FileResponse(self._html_path)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    async def _websocket(self, request: web.Request) -> web.WebSocketResponse:
        """Stream current state and future updates to a browser over localhost."""
        socket = web.WebSocketResponse(heartbeat=25, max_msg_size=64_000)
        await socket.prepare(request)
        self._clients.add(socket)
        try:
            if self._latest is not None:
                await socket.send_json(self._latest)
            async for message in socket:
                if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
        finally:
            self._clients.discard(socket)
        return socket

    async def _chart_catalog(self, request: web.Request) -> web.Response:
        """Return an exchange catalog only when the chart page asks for it."""
        try:
            source = request.query.get("source", "")
            if request.query.get("refresh") == "1":
                payload = await self.chart_sources.catalog(source, force=True)
            else:
                payload = await self.chart_sources.catalog(source)
        except ChartSourceError as exc:
            return web.json_response({"error": str(exc)}, status=exc.status)
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def _chart_candles(self, request: web.Request) -> web.Response:
        """Fetch history for one selected chart; never enroll a catalog symbol in trading."""
        try:
            limit = int(request.query.get("limit", "500"))
            payload = await self.chart_sources.candles(
                request.query.get("source", ""), request.query.get("symbol", ""),
                request.query.get("timeframe", "1m"), limit,
            )
        except ValueError as exc:
            raise web.HTTPBadRequest(text="Chart history limit must be an integer.") from exc
        except ChartSourceError as exc:
            return web.json_response({"error": str(exc)}, status=exc.status)
        return web.json_response(payload, headers={"Cache-Control": "no-store"})
