"""Tests for the standalone Trade HTTP server (independent of Waerhouse)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import aiohttp

from trade.config import TradeStore
from trade.server import TradeServer

FIX = Path(__file__).resolve().parent / "fixtures" / "trading"


def test_standalone_server_status_events_ai_picker_and_mobile_assets(tmp_path):
    bots = tmp_path / "trading_bots"
    (bots / "memecoin_pilot").mkdir(parents=True)
    store = TradeStore(tmp_path / "trade_home")
    store.save_settings({
        "trading_enabled": True,
        "trading_feed_dir": str(FIX),
        "trading_bots_dir": str(bots),
    })

    async def _run():
        server = TradeServer(store=store, host="127.0.0.1", port=0, start_picker=False)
        await server.start()
        base = server.base_url
        try:
            async with aiohttp.ClientSession(trust_env=False) as session:
                async with session.get(base + "/api/v1/health") as r:
                    assert r.status == 200
                    body = await r.json()
                    assert body["ok"] is True and body["app"] == "trade"

                async with session.get(base + "/api/v1/trading/status") as r:
                    assert r.status == 200
                    st = await r.json()
                    assert st["state"] in ("ok", "stale")
                    assert any(c.get("name") == "sniper" for c in (st.get("components") or []))

                async with session.get(base + "/api/v1/trading/events?limit=20") as r:
                    assert r.status == 200
                    ev = await r.json()
                    assert isinstance(ev.get("events"), list)

                async with session.get(base + "/api/v1/trading/ai-picker") as r:
                    assert r.status == 200
                    ap = await r.json()
                    assert ap["settings"]["provider"] == "grokbot"

                async with session.post(
                    base + "/api/v1/trading/ai-picker",
                    json={"enabled": True, "provider": "grokbot", "model": "grok-bot"},
                ) as r:
                    assert r.status == 200
                    saved = await r.json()
                    assert saved["settings"]["enabled"] is True

                # Verify exact settings file format on disk (Trading Boss compatibility)
                raw = json.loads((bots / "memecoin_pilot" / "ai_picker_settings.json").read_text(encoding="utf-8"))
                assert set(raw.keys()) == {"enabled", "provider", "model", "updated_ts"}
                assert raw["enabled"] is True
                assert raw["provider"] == "grokbot"
                assert raw["model"] == "grok-bot"

                async with session.get(base + "/mobile/trading.js") as r:
                    assert r.status == 200
                    js = await r.text()
                    assert "export function mount(" in js
                    assert "createModelSelect" in js
                    assert "buy" not in js.lower().replace("no buy/sell", "")

                async with session.get(base + "/mobile/../config.py") as r:
                    assert r.status == 404

                # Read-only check: no buy/sell/order routes exist
                for bad in ("/api/v1/trading/buy", "/api/v1/trading/sell", "/api/v1/trading/order"):
                    async with session.post(base + bad, json={}) as r:
                        assert r.status == 404
        finally:
            await server.stop()

    asyncio.run(_run())
