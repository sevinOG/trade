"""Read-only research_shadows.json reader: missing, present, malformed, schema_version 1."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trade import service, shadows
from trade.ui.trading_page import TradingPage

FIX = Path(__file__).parent / "fixtures" / "trading"
# Fixture updated_ts is naive ET 2030-01-02T16:00:00.
NOW = datetime(2030, 1, 2, 21, 5, tzinfo=timezone.utc)


def test_missing_file_is_no_data(tmp_path):
    out = shadows.read_shadows(tmp_path / "missing.json")
    assert out["state"] == "no data"
    assert shadows.format_lines(out) == ["no data"]
    assert shadows.read_shadows(None)["state"] == "no data"


def test_malformed_file_is_no_data(tmp_path):
    bad = tmp_path / "research_shadows.json"
    bad.write_text("{half", encoding="utf-8")
    assert shadows.read_shadows(bad)["state"] == "no data"
    bad.write_text("[1, 2]", encoding="utf-8")
    assert shadows.read_shadows(bad)["state"] == "no data"
    bad.write_text("not json", encoding="utf-8")
    assert shadows.format_lines(shadows.read_shadows(bad)) == ["no data"]


def test_schema_v1_fixture_reads_sections_and_strips_secrets():
    out = shadows.read_shadows(FIX / "research_shadows.json", now=NOW)
    assert out["state"] == "ok"
    assert out["schema_version"] == 1
    assert out["updated_ts"] == "2030-01-02T16:00:00"
    assert out["stale"] is False
    sniper = out["sniper_research"]
    assert sniper["present"] is True
    assert sniper["candidates_today"] == 20
    assert sniper["hq_pass_7d"] == 33
    assert sniper["rejection_counts_today"]["holder_quality"] == 5
    assert sniper["rejection_counts_7d"]["future_filter"] == 2
    assert "api_key" not in json.dumps(sniper["last_20_rejections"])
    rows = shadows.rejection_chart_rows(sniper)
    assert ("holder_quality", 5, 30) in rows
    assert ("future_filter", 0, 2) in rows
    kalshi = out["kalshi_weather_shadow"]
    assert kalshi["today_pnl_usd"] == 6.0
    assert kalshi["today_baseline_pnl_usd"] == 2.0
    assert kalshi["wins"] == 6 and kalshi["settled_trades"] == 10
    small = out["smallcap_shadows"]["sleeves"]
    assert small["original_shadow"]["present"] is True
    assert small["variant_rvol_pullback"]["metrics"]["today_pnl_usd"] == -2.0
    assert small["spy_benchmark"]["present"] is True
    assert out["extra"]["future_section"]["hello"] == "world"


def test_missing_section_is_no_data_and_extra_fields_ok(tmp_path):
    path = tmp_path / "research_shadows.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "updated_ts": "2030-01-02T16:00:00",
                "sniper_research": {"candidates_today": 1, "unknown_inner": True},
                "brand_new": {"x": 1},
            }
        ),
        encoding="utf-8",
    )
    out = shadows.read_shadows(path, now=NOW)
    assert out["state"] == "ok"
    assert out["sniper_research"]["present"] is True
    assert out["sniper_research"]["extra"]["unknown_inner"] is True
    assert out["kalshi_weather_shadow"]["state"] == "no data"
    assert out["smallcap_shadows"]["state"] == "no data"
    assert out["extra"]["brand_new"]["x"] == 1


def test_stale_hint_when_updated_ts_is_old():
    later = NOW + timedelta(minutes=20)
    out = shadows.read_shadows(FIX / "research_shadows.json", now=later)
    assert out["stale"] is True
    assert "stale" in out["stale_hint"]


def test_path_is_configurable(tmp_path):
    explicit = tmp_path / "custom.json"
    assert shadows.resolve_path({"trading_research_shadows_path": str(explicit)}) == explicit
    bots = tmp_path / "trading_bots"
    expected = bots / "_dashboard" / "research_shadows.json"
    assert shadows.resolve_path({"trading_bots_dir": str(bots)}) == expected


def test_service_payload_missing_and_present(tmp_path):
    missing = service.shadows_payload(settings={"trading_research_shadows_path": str(tmp_path / "nope.json")})
    assert missing["state"] == "no data"
    present = service.shadows_payload(settings={"trading_research_shadows_path": str(FIX / "research_shadows.json")})
    assert present["state"] == "ok"


def _write_fresh_fixture(path: Path) -> None:
    data = json.loads((FIX / "research_shadows.json").read_text(encoding="utf-8"))
    data["updated_ts"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    path.write_text(json.dumps(data), encoding="utf-8")


def test_trading_tab_shows_no_data_when_shadows_missing(qtbot, tmp_path):
    from trade.config import TradeStore as Store

    Store().save_settings(
        {
            "trading_enabled": True,
            "trading_feed_dir": str(FIX),
            "trading_research_shadows_path": str(tmp_path / "missing.json"),
        }
    )
    service.reset_for_tests()
    page = TradingPage(None)
    qtbot.addWidget(page)
    page.refresh()
    assert page.shadows.text() == "no data"
    assert page.kalshi.text() == "no data"
    assert page.smallcap.text() == "no data"
    assert page.log.isReadOnly()


def test_trading_tab_shows_schema_v1_shadows(qtbot, tmp_path):
    from trade.config import TradeStore as Store

    fresh = tmp_path / "research_shadows.json"
    _write_fresh_fixture(fresh)
    Store().save_settings(
        {
            "trading_enabled": True,
            "trading_feed_dir": str(FIX),
            "trading_research_shadows_path": str(fresh),
        }
    )
    service.reset_for_tests()
    page = TradingPage(None)
    qtbot.addWidget(page)
    page.refresh()
    assert "updated_ts" in page.shadows_updated.text()
    assert "Sniper research" in page.shadows.text()
    assert "Today P&L" in page.kalshi.text()
    assert "baseline" in page.kalshi.text()
    assert "Wins/settled 6 / 10" in page.kalshi.text()
    assert "Original shadow" in page.smallcap.text()
    assert "SPY benchmark" in page.smallcap.text()
    assert page.rejection_chart.chart().series()
    assert page.log.isReadOnly()
    from PySide6.QtWidgets import QPushButton

    buttons = [b.text().lower() for b in page.findChildren(QPushButton)]
    assert not any(word in text for text in buttons for word in ("buy", "sell", "order"))


def test_trading_tab_malformed_shadows_do_not_crash(qtbot, tmp_path):
    from trade.config import TradeStore as Store

    bad = tmp_path / "research_shadows.json"
    bad.write_text("{nope", encoding="utf-8")
    Store().save_settings(
        {
            "trading_enabled": True,
            "trading_feed_dir": str(FIX),
            "trading_research_shadows_path": str(bad),
        }
    )
    page = TradingPage(None)
    qtbot.addWidget(page)
    page.refresh()
    assert page.shadows.text() == "no data"
