"""Standalone desktop GUI window for Trade (Trade.exe / launch_trade.pyw)."""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading

from PySide6.QtWidgets import QApplication, QMainWindow

from trade.config import base_url_from_settings
from trade.server import TradeServer
from trade.ui.trading_page import TradingPage


class TradeWindow(QMainWindow):
    def __init__(self, *, base_url: str = "") -> None:
        super().__init__()
        self.setWindowTitle("Trade — Read-Only Monitor & AI Picker")
        self.resize(1120, 780)
        self.page = TradingPage(window=None, parent=self, base_url=base_url)
        self.setCentralWidget(self.page)

    def closeEvent(self, event) -> None:
        try:
            self.page.ai_picker.shutdown()
        except Exception:
            pass
        super().closeEvent(event)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Standalone Trade desktop GUI.")
    parser.add_argument("--base-url", default="", help="Connect to an already-running Trade server URL")
    parser.add_argument("--embed-server", action="store_true", help="Also run an embedded Trade server in-process")
    args = parser.parse_args(argv)

    server_thread = None
    loop = None
    server = None
    base_url = args.base_url.strip()

    if args.embed_server and not base_url:
        ready = threading.Event()
        holder: dict[str, str] = {}

        def _run_srv():
            nonlocal loop, server
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            server = TradeServer()
            loop.run_until_complete(server.start())
            holder["url"] = server.base_url
            ready.set()
            try:
                loop.run_forever()
            finally:
                loop.run_until_complete(server.stop())
                loop.close()

        server_thread = threading.Thread(target=_run_srv, name="trade-server", daemon=True)
        server_thread.start()
        ready.wait(timeout=5.0)
        base_url = holder.get("url", base_url_from_settings())

    app = QApplication.instance() or QApplication(sys.argv)
    win = TradeWindow(base_url=base_url)
    win.show()
    rc = app.exec()
    if loop is not None and loop.is_running():
        loop.call_soon_threadsafe(loop.stop)
    if server_thread is not None:
        server_thread.join(timeout=3.0)
    return rc


if __name__ == "__main__":
    sys.exit(main())
