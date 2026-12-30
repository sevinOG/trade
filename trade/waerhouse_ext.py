"""Waerhouse extension entry point for the standalone Trade app."""

from __future__ import annotations

from pathlib import Path

from trade.config import base_url_from_settings

TRADE_ICON_SVG = '<path d="M4 17l5-5 3 3 7-8"/><path d="M15 7h4v4"/>'
MOBILE_DIR = Path(__file__).resolve().parent / "mobile_web"
APP_DIR = Path(__file__).resolve().parent.parent

# Lets Waerhouse start the standalone Trade window when the Trade tab is dragged out of it.
STANDALONE = {
    "launch": ["{pythonw}", "{dir}/launch_trade.pyw"],
    "cwd": "{dir}",
    "detect": ["{dir}/launch_trade.pyw"],
    "dir": str(APP_DIR),
    "repo": "sevinOG/trade",
    "private": False,
    "install_url": "https://github.com/sevinOG/trade",
}


def _make_desktop_widget(window, ext):
    from trade.ui.trading_page import TradingPage

    return TradingPage(window=window, base_url=ext.base_url)


def get_extension(*, base_url: str | None = None):
    """Return a waerhouse.extensions.Extension pointing at the standalone Trade server."""
    from waerhouse.extensions import Extension

    url = (base_url or base_url_from_settings()).rstrip("/")
    return Extension(
        id="trade",
        label="Trade",
        icon_svg=TRADE_ICON_SVG,
        base_url=url,
        health_path="/api/v1/health",
        api_prefix="/api/v1/trading",
        mobile_module="trading.js",
        mobile_css="trading.css",
        mobile_dir=MOBILE_DIR,
        desktop_widget_factory=_make_desktop_widget,
        nav_order=50,
        description="Read-only Trading status monitor, research shadows, and AI picker (standalone server).",
        standalone=dict(STANDALONE),
    )
