"""End-to-end integration test: Trade standalone server + Waerhouse extension hooks."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from pathlib import Path

import aiohttp
import pytest

from trade.config import TradeStore
from trade.server import TradeServer
from trade.waerhouse_ext import get_extension

FIX = Path(__file__).resolve().parent / "fixtures" / "trading"


def _has_waerhouse() -> bool:
    try:
        import waerhouse.extensions  # noqa: F401
        return True
    except ImportError:
        return False


@pytest.mark.skipif(not _has_waerhouse(), reason="waerhouse package not on PYTHONPATH")
def test_waerhouse_proxies_standalone_trade_and_survives_restarts(tmp_path, monkeypatch):
    from waerhouse import extensions
    from waerhouse.host.server import Host
    from waerhouse.mobile.runtime import MobileRuntime
    
    monkeypatch.setenv("WAERHOUSE_DISABLE_EXTENSIONS", "1")
    extensions.registry().clear()

    bots = tmp_path / "trading_bots"
    (bots / "memecoin_pilot").mkdir(parents=True)
    trade_store = TradeStore(tmp_path / "trade_home")
    trade_store.save_settings({"trading_enabled": True, "trading_feed_dir": str(FIX), "trading_bots_dir": str(bots)})

    async def _run():
        trade_srv = TradeServer(store=trade_store, host="127.0.0.1", port=0, start_picker=False)
        await trade_srv.start()

        # Register Trade extension into Waerhouse pointing at the standalone server.
        ext = get_extension(base_url=trade_srv.base_url)
        extensions.registry().register(ext)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        wh_port = sock.getsockname()[1]
        sock.close()

        wh_host = Host(tmp_path / "wh_home")
        wh_host.start()
        wh_runtime = MobileRuntime(wh_host)
        wh_runtime.apply({"mobile_enabled": True, "mobile_port": wh_port, "mobile_allow_loopback": True})
        wh_base = f"http://127.0.0.1:{wh_port}"
        code = wh_runtime.snapshot()["code"]

        try:
            async with aiohttp.ClientSession(trust_env=False) as session:
                async with session.post(wh_base + "/api/v1/pair", json={"code": code, "device_name": "Phone"}) as r:
                    token = (await r.json())["token"]
                headers = {"Authorization": f"Bearer {token}"}

                # 1. /api/v1/me exposes Trade extension tab
                async with session.get(wh_base + "/api/v1/me", headers=headers) as r:
                    me = await r.json()
                    ids = [e["id"] for e in me["extensions"]]
                    assert "trade" in ids

                # 2. Waerhouse serves Trade's mobile JS/CSS
                async with session.get(wh_base + "/ext/trade/trading.js") as r:
                    assert r.status == 200
                async with session.get(wh_base + "/ext/trade/trading.css") as r:
                    assert r.status == 200

                # 3. Waerhouse proxies /api/v1/trading/* to standalone Trade server (with auth)
                async with session.get(wh_base + "/api/v1/trading/status") as r:
                    assert r.status == 401
                async with session.get(wh_base + "/api/v1/trading/status", headers=headers) as r:
                    assert r.status == 200
                    st = await r.json()
                    assert st["state"] in ("ok", "stale")
                async with session.post(
                    wh_base + "/api/v1/trading/ai-picker",
                    headers=headers,
                    json={"enabled": True, "provider": "grokbot", "model": "grok-bot"},
                ) as r:
                    assert r.status == 200
                    assert (await r.json())["settings"]["enabled"] is True

                # 4. Stop Waerhouse: standalone Trade server stays UP and serving AI picker!
                wh_runtime.stop()
                wh_host.stop()
                async with session.get(trade_srv.base_url + "/api/v1/trading/ai-picker") as r:
                    assert r.status == 200
                    assert (await r.json())["settings"]["enabled"] is True

                # 5. Restart Waerhouse, then stop Trade server: Waerhouse reports clean 503 offline
                wh_host = Host(tmp_path / "wh_home")
                wh_host.start()
                wh_runtime = MobileRuntime(wh_host)
                wh_runtime.apply({"mobile_enabled": True, "mobile_port": wh_port, "mobile_allow_loopback": True})
                await trade_srv.stop()

                async with session.get(wh_base + "/api/v1/trading/status", headers=headers) as r:
                    assert r.status == 503
                    assert (await r.json())["error"] == "extension_offline"
        finally:
            try:
                wh_runtime.stop()
            except Exception:
                pass
            try:
                wh_host.stop()
            except Exception:
                pass
            await trade_srv.stop()
            extensions.registry().clear()

    asyncio.run(_run())


@pytest.mark.skipif(not _has_waerhouse(), reason="waerhouse package not on PYTHONPATH")
def test_desktop_main_window_shows_trade_tab_when_extension_present(qtbot, tmp_path, monkeypatch):
    from waerhouse import extensions
    from waerhouse.client import HostClient
    from waerhouse.host.server import Host
    from waerhouse.ui.main_window import MainWindow

    monkeypatch.setenv("WAERHOUSE_DISABLE_EXTENSIONS", "1")
    extensions.registry().clear()
    extensions.registry().register(get_extension(base_url="http://127.0.0.1:19999"))

    wh_host = Host(tmp_path / "wh_home")
    wh_host.start()
    try:
        win = MainWindow(HostClient(wh_host.base_url(), wh_host.token))
        qtbot.addWidget(win)
        labels = [win.main_tabs.tabText(i) for i in range(win.main_tabs.count())]
        assert "Trade" in labels
        page = win.extension_pages["trade"]
        assert page._offline is True
        assert "offline" in page.summary.text().lower()
    finally:
        extensions.registry().clear()
        wh_host.stop()
