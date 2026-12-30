"""Standalone HTTP server for Trade (feed status/events + AI picker + mobile UI assets).

Runs independently of Waerhouse so restarting Waerhouse never interrupts the Trading Boss
bridge or AI picker background loop.
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from pathlib import Path
from typing import Any

from aiohttp import web

from trade import __version__
from trade import picker_agent, service
from trade.config import DEFAULT_HOST, DEFAULT_PORT, TradeStore

MOBILE_DIR = Path(__file__).resolve().parent / "mobile_web"


def _json_error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": code, "message": message}, status=status)


def _resolve_mobile_file(tail: str) -> Path | None:
    rel = (tail or "").lstrip("/")
    if not rel or ".." in Path(rel).parts:
        return None
    root = MOBILE_DIR.resolve()
    target = (root / rel).resolve()
    if root not in target.parents and target != root:
        return None
    return target if target.is_file() else None


class TradeServer:
    """Async standalone aiohttp server hosting Trade endpoints and the AI picker loop."""

    def __init__(
        self,
        store: Any = None,
        *,
        host: str | None = None,
        port: int | None = None,
        start_picker: bool = True,
    ) -> None:
        self.store = store if store is not None else TradeStore()
        cfg = self.store.settings()
        self.host = host if host is not None else str(cfg.get("host") or DEFAULT_HOST)
        self.port = int(port if port is not None else int(cfg.get("port") or DEFAULT_PORT))
        self.start_picker = start_picker
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._picker = None
        self.bound_port: int = self.port

    def build_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/v1/health", self._health)
        app.router.add_get("/api/v1/trading/status", self._trading_status)
        app.router.add_get("/api/v1/trading/events", self._trading_events)
        app.router.add_get("/api/v1/trading/ai-picker", self._ai_picker_get)
        app.router.add_get("/api/v1/trading/ai-picker/models", self._ai_picker_models)
        app.router.add_post("/api/v1/trading/ai-picker", self._ai_picker_save)
        app.router.add_get("/api/v1/trading/config", self._config_get)
        app.router.add_post("/api/v1/trading/config", self._config_save)
        app.router.add_get("/mobile/{tail:.*}", self._mobile_asset)
        return app

    async def start(self) -> None:
        if self.start_picker:
            self._picker = picker_agent.start(self.store)
        app = self.build_app()
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()
        if self._site._server and self._site._server.sockets:
            self.bound_port = int(self._site._server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        if self._picker is not None:
            try:
                self._picker.stop()
            except Exception:
                pass
            self._picker = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    @property
    def base_url(self) -> str:
        h = "127.0.0.1" if self.host in ("0.0.0.0", "::") else self.host
        return f"http://{h}:{self.bound_port}"

    async def _health(self, request: web.Request) -> web.Response:
        picker_state = self._picker.status() if self._picker is not None else {"runs_here": False}
        return web.json_response({
            "ok": True,
            "app": "trade",
            "version": __version__,
            "picker": picker_state,
        })

    async def _trading_status(self, request: web.Request) -> web.Response:
        payload = await asyncio.to_thread(service.status_payload, self.store)
        return web.json_response(payload)

    async def _trading_events(self, request: web.Request) -> web.Response:
        query = request.query

        def _int(name: str) -> int | None:
            raw = query.get(name)
            if raw is None or raw == "":
                return None
            try:
                return int(raw)
            except ValueError:
                return None

        limit = _int("limit") or 200
        payload = await asyncio.to_thread(
            lambda: service.events_payload(
                self.store, since=_int("since"), generation=_int("generation"), limit=limit
            )
        )
        return web.json_response(payload)

    async def _ai_picker_get(self, request: web.Request) -> web.Response:
        payload = await asyncio.to_thread(service.ai_picker_payload, self.store)
        return web.json_response(payload)

    async def _ai_picker_models(self, request: web.Request) -> web.Response:
        provider = str(request.query.get("provider") or "grokbot")[:120]
        payload = await asyncio.to_thread(service.ai_picker_models, provider, self.store)
        return web.json_response(payload)

    async def _ai_picker_save(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json_error(400, "bad_request", "Send a JSON object.")
        try:
            payload = await asyncio.to_thread(service.ai_picker_save, body, self.store)
        except ValueError as exc:
            return _json_error(400, "bad_request", str(exc)[:180])
        except OSError as exc:
            return _json_error(500, "error", f"Could not write the picker settings ({type(exc).__name__}).")
        return web.json_response(payload)

    async def _config_get(self, request: web.Request) -> web.Response:
        return web.json_response(self.store.settings())

    async def _config_save(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return _json_error(400, "bad_request", "Send a JSON object.")
        if not isinstance(body, dict):
            return _json_error(400, "bad_request", "Send a JSON object.")
        saved = await asyncio.to_thread(self.store.save_settings, body)
        return web.json_response(saved)

    async def _mobile_asset(self, request: web.Request) -> web.StreamResponse:
        target = _resolve_mobile_file(request.match_info.get("tail", ""))
        if target is None:
            return web.Response(status=404, text="Not found")
        return web.FileResponse(target, headers={"Cache-Control": "no-store"})


async def _serve_forever(server: TradeServer) -> None:
    await server.start()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await stop_event.wait()
    finally:
        await server.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the standalone Trade server and AI picker.")
    parser.add_argument("--host", default=None, help=f"Bind host (default {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=None, help=f"Bind port (default {DEFAULT_PORT})")
    parser.add_argument("--no-picker", action="store_true", help="Disable the background AI picker timer")
    args = parser.parse_args(argv)
    server = TradeServer(host=args.host, port=args.port, start_picker=not args.no_picker)
    try:
        asyncio.run(_serve_forever(server))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
