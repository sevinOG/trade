"""Read-only trading feed, desktop tab and phone endpoints."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from trade import feed, service

FIX = Path(__file__).parent / "fixtures" / "trading"
FIXTURE_UPDATED = feed.parse_ts(json.loads((FIX / "status.json").read_text())["updated_at"])
NOW = FIXTURE_UPDATED + timedelta(seconds=10)


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def write_status(path: Path, **over) -> dict:
    data = json.loads((FIX / "status.json").read_text())
    data.update(over)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


# -- status -----------------------------------------------------------------

def test_fixture_status_is_ok_and_ordered():
    out = feed.read_status(FIX / "status.json", NOW)
    assert out["state"] == "ok"
    assert [c["name"] for c in out["components"]] == ["sniper", "watchdog", "stock_pilot", "paper_stock", "paper_crypto"]
    sniper = out["components"][0]
    assert sniper["label"].startswith("Memecoin sniper")
    assert sniper["heartbeat_age_s"] is not None and sniper["heartbeat_age_s"] < 120
    fixture_pnl = json.loads((FIX / "status.json").read_text())["pnl"]
    assert out["pnl"]["realized_today"] == fixture_pnl["realized_today"]
    assert out["pnl"]["by_component"]["stock_pilot"]["equity_usd"] == fixture_pnl["by_component"]["stock_pilot"]["equity_usd"]
    assert out["components"][2]["name"] == "stock_pilot"


def test_file_older_than_120s_is_stale_and_components_down(tmp_path):
    p = tmp_path / "status.json"
    write_status(p, updated_at=iso(NOW - timedelta(seconds=121)))
    out = feed.read_status(p, NOW)
    assert out["state"] == "stale" and out["file_stale"]
    states = {c["name"]: c["state"] for c in out["components"]}
    assert states["sniper"] == "down"
    assert states["watchdog"] == "off"  # off on purpose stays off


def test_component_uses_its_own_stale_after(tmp_path):
    p = tmp_path / "status.json"
    data = json.loads((FIX / "status.json").read_text())
    data["updated_at"] = iso(NOW)
    # sniper heartbeat 400 s old, stale_after_s 300 -> down
    data["components"]["sniper"]["heartbeat_at"] = iso(NOW - timedelta(seconds=400))
    # watchdog: give it state ok, heartbeat 150 s old, stale_after_s 300 -> still ok
    data["components"]["watchdog"]["state"] = "ok"
    data["components"]["watchdog"].update(state="ok", stale_after_s=300)
    data["components"]["watchdog"]["heartbeat_at"] = iso(NOW - timedelta(seconds=150))
    # paper_stock has no stale_after_s: default 120 s; 150 s old -> down
    data["components"]["paper_stock"].pop("stale_after_s")
    data["components"]["paper_stock"]["heartbeat_at"] = iso(NOW - timedelta(seconds=150))
    # stock pilot idle for hours with a long stale_after_s, reported off
    data["components"]["stock_pilot"]["heartbeat_at"] = iso(NOW - timedelta(hours=10))
    p.write_text(json.dumps(data))
    out = feed.read_status(p, NOW)
    states = {c["name"]: (c["state"], c["stale"]) for c in out["components"]}
    assert states["sniper"] == ("down", True)
    assert states["watchdog"] == ("ok", False)
    assert states["paper_stock"] == ("down", True)
    assert states["stock_pilot"] == ("ok", False)  # 10 h old, but its schedule-aware stale_after_s is days
    assert out["state"] == "down"


def test_parser_tolerates_unknown_fields_and_odd_values(tmp_path):
    p = tmp_path / "status.json"
    p.write_text(json.dumps({
        "schema": 2,
        "updated_at": iso(NOW),
        "future_top": {"x": 1},
        "components": {
            "sniper": {"state": "OK", "label": "armed", "heartbeat_at": iso(NOW), "mode": "live", "private_key": "nope"},
            "zeta": "warn",
            "bad": {"state": 5, "heartbeat_at": "not a date"},
        },
        "pnl": {"realized_today": "3.5", "by_component": {"sniper": 1.25}},
    }))
    out = feed.read_status(p, NOW)
    comps = {c["name"]: c for c in out["components"]}
    assert comps["sniper"]["state"] == "ok"
    assert comps["sniper"]["extra"] == {"mode": "live"}
    assert comps["sniper"]["stale_after_s"] == 120.0
    assert comps["zeta"]["state"] == "down"  # a bare state string has no heartbeat, so it is stale
    assert comps["bad"]["state"] == "down"  # no heartbeat and not off
    assert out["extra"] == {"future_top": {"x": 1}}
    assert out["pnl"]["realized_today"] == 3.5
    assert out["pnl"]["currency"] == "USD"
    assert out["pnl"]["by_component"]["sniper"]["realized_today"] == 1.25
    assert [c["name"] for c in out["components"]] == ["sniper", "bad", "zeta"]


def test_missing_and_broken_status(tmp_path):
    assert feed.read_status(tmp_path / "nope.json", NOW)["state"] == "missing"
    bad = tmp_path / "status.json"
    bad.write_text("{half")
    assert feed.read_status(bad, NOW)["state"] == "unreadable"
    bad.write_text("[1, 2]")
    assert feed.read_status(bad, NOW)["state"] == "unreadable"
    assert feed.read_status(None, NOW)["state"] == "missing"


def test_paths_from_folder_or_explicit(tmp_path):
    s, e = feed.resolve_paths({"trading_feed_dir": str(tmp_path)})
    assert s == tmp_path / "status.json" and e == tmp_path / "events.jsonl"
    s, e = feed.resolve_paths({"trading_feed_dir": str(tmp_path), "trading_events_path": str(tmp_path / "x.log")})
    assert e == tmp_path / "x.log"
    assert feed.resolve_paths({}) == (None, None)


# -- events -----------------------------------------------------------------

def append(path: Path, *events, newline=True):
    with open(path, "a", encoding="utf-8") as h:
        for e in events:
            h.write((json.dumps(e) if isinstance(e, dict) else e) + ("\n" if newline else ""))


def test_tail_reads_fixture_and_skips_bad_lines(tmp_path):
    p = tmp_path / "events.jsonl"
    shutil.copy(FIX / "events.jsonl", p)
    append(p, "not json", "[1]", {"ts": iso(NOW), "component": "x", "level": "weird", "msg": "m", "extra": 1})
    tail = feed.EventTail(p)
    snap = tail.snapshot()
    base = len([l for l in (FIX / "events.jsonl").read_text().splitlines() if l.strip()])
    assert len(snap["events"]) == base + 1
    assert any(e["level"] == "trade" for e in snap["events"])
    assert snap["events"][-1]["level"] == "weird"
    assert snap["cursor"] == snap["events"][-1]["id"]


def test_tail_only_new_lines_partial_line_and_since(tmp_path):
    p = tmp_path / "events.jsonl"
    append(p, {"msg": "one"}, {"msg": "two"})
    tail = feed.EventTail(p)
    first = tail.snapshot()
    assert [e["msg"] for e in first["events"]] == ["one", "two"]
    append(p, '{"msg": "thr', newline=False)
    assert [e["msg"] for e in tail.snapshot()["events"]] == ["one", "two"]
    append(p, 'ee"}')
    inc = tail.snapshot(since=first["cursor"], generation=first["generation"])
    assert [e["msg"] for e in inc["events"]] == ["three"]
    assert inc["reset"] is False
    again = tail.snapshot(since=inc["cursor"], generation=inc["generation"])
    assert again["events"] == [] and again["cursor"] == inc["cursor"]


def test_tail_survives_truncation_rotation_and_removal(tmp_path):
    p = tmp_path / "events.jsonl"
    append(p, {"msg": "a"}, {"msg": "b"}, {"msg": "c"})
    tail = feed.EventTail(p)
    first = tail.snapshot()
    # truncation in place
    p.write_text(json.dumps({"msg": "fresh"}) + "\n")
    snap = tail.snapshot(since=first["cursor"], generation=first["generation"])
    assert snap["reset"] is True and snap["generation"] == first["generation"] + 1
    assert [e["msg"] for e in snap["events"]] == ["fresh"]
    # rotation: rename away and start a new file (bigger than before)
    os.replace(p, tmp_path / "events.jsonl.1")
    append(p, {"msg": "r1"}, {"msg": "r2"}, {"msg": "r3"}, {"msg": "r4"})
    snap2 = tail.snapshot(since=snap["cursor"], generation=snap["generation"])
    assert snap2["reset"] is True
    assert [e["msg"] for e in snap2["events"]] == ["r1", "r2", "r3", "r4"]
    # removal, then recreation
    p.unlink()
    gone = tail.snapshot()
    assert gone["error"]
    append(p, {"msg": "new"})
    snap3 = tail.snapshot(since=snap2["cursor"], generation=snap2["generation"])
    assert snap3["reset"] is True
    assert [e["msg"] for e in snap3["events"]] == ["new"]


def test_tail_keeps_last_n(tmp_path):
    p = tmp_path / "events.jsonl"
    append(p, *[{"msg": str(i)} for i in range(50)])
    tail = feed.EventTail(p, keep=20)
    snap = tail.snapshot(limit=5)
    assert [e["msg"] for e in snap["events"]] == ["45", "46", "47", "48", "49"]
    assert len(tail.poll()) == 20


def test_event_secret_like_fields_are_dropped():
    line = json.dumps({"msg": "x", "data": {"mint": "A", "private_key": "k", "nested": {"api_key": "k"}}})
    ev = feed.parse_event(line, 0)
    assert ev["data"] == {"mint": "A", "nested": {}}


def test_fake_writer_makes_readable_feed(tmp_path):
    import subprocess

    subprocess.run([sys.executable, str(FIX / "fake_writer.py"), str(tmp_path), "--once"], check=True)
    assert feed.read_status(tmp_path / "status.json")["state"] in ("ok", "warn")
    assert feed.EventTail(tmp_path / "events.jsonl").snapshot()["events"]
    assert not list(tmp_path.glob(".status*"))


# -- settings and service ---------------------------------------------------

def test_settings_default_off_and_roundtrip():
    from trade.config import TradeStore as Store

    store = Store()
    s = store.settings()
    assert s["trading_enabled"] is False
    # Linux defaults to no folder; on Windows the default is the feed folder under the user's profile.
    assert s["trading_feed_dir"] == (str(Path.home() / "trading_feed") if os.name == "nt" else "")
    assert s.get("trading_research_shadows_path") == ""
    assert "trading_supervise" not in s and "trading_command" not in s
    saved = store.save_settings({"trading_enabled": True, "trading_feed_dir": str(FIX)})
    assert saved["trading_enabled"] is True
    assert service.status_payload(store)["enabled"] is True


def test_payloads_off_by_default():
    service.reset_for_tests()
    assert service.status_payload(settings={})["enabled"] is False
    assert service.events_payload(settings={})["events"] == []


def test_payloads_with_fixture_folder():
    service.reset_for_tests()
    settings = {"trading_enabled": True, "trading_feed_dir": str(FIX)}
    status = service.status_payload(settings=settings, now=NOW)
    assert status["state"] == "ok"
    events = service.events_payload(settings=settings)
    assert len(events["events"]) == len([l for l in (FIX / "events.jsonl").read_text().splitlines() if l.strip()])


# -- desktop tab ------------------------------------------------------------

def test_trading_tab_renders_fixture(qtbot, monkeypatch):
    from trade.config import TradeStore as Store
    from trade.ui.trading_page import TradingPage

    Store().save_settings({"trading_enabled": True, "trading_feed_dir": str(FIX)})
    monkeypatch.setattr(feed, "read_status", _fixed_now(feed.read_status))
    service.reset_for_tests()
    page = TradingPage(None)
    qtbot.addWidget(page)
    page.refresh()
    assert "armed" in page.lights["sniper"].state.text()
    assert "OK" in page.lights["stock_pilot"].state.text()
    assert "realized today" in page.pnl.text()
    assert "FAKECOIN01" in page.log.toPlainText() and " ET" in page.log.toPlainText()
    assert page.log.isReadOnly()


def _fixed_now(fn):
    def wrapper(path, now=None):
        return fn(path, NOW)
    return wrapper


def test_trading_tab_off_by_default(qtbot):
    from trade.ui.trading_page import TradingPage

    page = TradingPage(None)
    qtbot.addWidget(page)
    assert "off" in page.summary.text().lower()
    assert not page.setup.isVisible()


def test_standalone_window_and_extension_wire_trading_page():
    win_src = (Path(__file__).parents[1] / "trade" / "ui" / "standalone_window.py").read_text(encoding="utf-8")
    ext_src = (Path(__file__).parents[1] / "trade" / "waerhouse_ext.py").read_text(encoding="utf-8")
    assert "TradingPage" in win_src
    assert "TradingPage" in ext_src

