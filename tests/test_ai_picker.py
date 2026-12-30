"""AI picker: settings file, gating, command building, pick/outcome join, desktop panel, phone API."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from trade import ai_picker as ap
from trade import picker_agent as pa

MINT_A = "FaketGaBsbnTA9o1VqgmQQSoMgrPQKHakhw3ifNtSrw"
MINT_B = "FakeNfHPTKhM3bP3Kkr6AWJcovZD8h4iH5cGJNewY51"
MINT_C = "FakemSPZYbjPyxW3A62fa5dFwGFTWXkXiiAGpAmKRst"


class FakeStore:
    def __init__(self, home: Path, bots: Path | None, agents=None, providers=None, extra=None):
        self.home = home
        self._s = {"trading_bots_dir": str(bots) if bots else ""}
        self._s.update(extra or {})
        self._agents = agents if agents is not None else [
            {"id": "a1", "name": "Scout", "provider_id": "p1", "model": "grok-4"},
            {"id": "a2", "name": "Boss Bot", "provider_id": "pb", "model": "", "bridge_bot": ""},
        ]
        self._providers = providers if providers is not None else [
            {"id": "p1", "kind": "xai"}, {"id": "pb", "kind": "bridge"},
        ]

    def settings(self):
        return dict(self._s)

    def list_agents(self):
        return [dict(a) for a in self._agents]

    def get_provider(self, pid):
        for p in self._providers:
            if p["id"] == pid:
                return dict(p)
        return None


@pytest.fixture
def bots(tmp_path):
    root = tmp_path / "trading_bots"
    (root / "memecoin_pilot").mkdir(parents=True)
    return root


@pytest.fixture
def settings(bots):
    return {"trading_bots_dir": str(bots)}


def pilot(bots):
    return bots / "memecoin_pilot"


# --- settings --------------------------------------------------------------------------------
def test_missing_file_reads_pilot_default(settings):
    s = ap.read_settings(settings)
    assert s["exists"] is False and s["enabled"] is True and s["provider"] == "grokbot" and s["model"] == ""


def test_settings_round_trip_and_shape(settings, bots):
    pilot(bots).joinpath(ap.SETTINGS_FILE).write_text('{"enabled": true, "provider": "grokbot", "model": ""}')
    assert ap.read_settings(settings)["status"] == "ok"
    now = datetime(2026, 12, 24, 3, 30, tzinfo=timezone.utc)
    back = ap.write_settings(settings, enabled=False, provider="waerhouse:Scout", model="grok-4", now=now)
    assert back["enabled"] is False and back["provider"] == "waerhouse:Scout" and back["model"] == "grok-4"
    data = json.loads(pilot(bots).joinpath(ap.SETTINGS_FILE).read_text())
    assert set(data) == {"enabled", "provider", "model", "updated_ts"}
    assert data["updated_ts"] == "2026-12-23T22:30:00-05:00"  # America/New_York, with offset
    assert not list(pilot(bots).glob("*.tmp"))


def test_atomic_write_uses_same_dir_temp_and_replace(settings, bots, monkeypatch):
    seen = {}
    real_replace = os.replace

    def spy(src, dst):
        seen["src_dir"] = Path(src).parent
        seen["dst"] = Path(dst)
        seen["old"] = Path(dst).read_text() if Path(dst).exists() else None
        return real_replace(src, dst)

    target = pilot(bots) / ap.SETTINGS_FILE
    target.write_text('{"enabled": true, "provider": "grokbot", "model": ""}')
    monkeypatch.setattr(ap.os, "replace", spy)
    ap.write_settings(settings, enabled=True, provider="grokbot", model="grok-bot")
    assert seen["src_dir"] == pilot(bots) and seen["dst"] == target
    assert json.loads(seen["old"])["model"] == ""  # old file intact until the replace


def test_failed_write_leaves_old_file(settings, bots, monkeypatch):
    target = pilot(bots) / ap.SETTINGS_FILE
    target.write_text('{"enabled": true, "provider": "grokbot", "model": ""}')

    def boom(*_a):
        raise OSError("disk")

    monkeypatch.setattr(ap.os, "replace", boom)
    with pytest.raises(OSError):
        ap.write_settings(settings, enabled=False, provider="grokbot", model="")
    assert json.loads(target.read_text())["enabled"] is True
    assert not [p for p in pilot(bots).iterdir() if p.name.endswith(".tmp")]


def test_write_touches_no_other_file(settings, bots):
    (pilot(bots) / "ledger.jsonl").write_text("{}\n")
    (bots / ".env").write_text("X=1\n")
    before = {p: p.read_bytes() for p in bots.rglob("*") if p.is_file()}
    ap.write_settings(settings, enabled=True, provider="grokbot", model="")
    after = {p: p.read_bytes() for p in bots.rglob("*") if p.is_file()}
    assert set(after) - set(before) == {pilot(bots) / ap.SETTINGS_FILE}
    for p, data in before.items():
        assert after[p] == data


@pytest.mark.parametrize("bad", ["openai", "waerhouse:", "xai:foo"])
def test_bad_provider_rejected(settings, bad):
    with pytest.raises(ValueError):
        ap.write_settings(settings, enabled=True, provider=bad, model="")


def test_enabled_must_be_bool(settings):
    with pytest.raises(ValueError):
        ap.write_settings(settings, enabled="yes", provider="grokbot", model="")


def test_malformed_file_reads_disabled(settings, bots):
    (pilot(bots) / ap.SETTINGS_FILE).write_text("{not json")
    s = ap.read_settings(settings)
    assert s["status"] == "malformed" and s["enabled"] is False


def test_default_root_on_windows(monkeypatch):
    from pathlib import PureWindowsPath

    monkeypatch.setattr(ap.os, "name", "nt")
    monkeypatch.setattr(ap, "_path", lambda t: t)
    assert PureWindowsPath(str(ap.bots_root({}))) == PureWindowsPath(ap.DEFAULT_BOTS_ROOT_NT)


def test_store_has_bots_dir_setting(home):
    from trade.config import TradeStore as Store

    st = Store()
    assert "trading_bots_dir" in st.settings()
    st.save_settings({"trading_bots_dir": "/x/trading_bots"})
    assert st.settings()["trading_bots_dir"] == "/x/trading_bots"
    assert st.settings()["ai_picker_grokbot_bridge"] is False


# --- providers / models ----------------------------------------------------------------------
def test_provider_choices(tmp_path, bots):
    store = FakeStore(tmp_path, bots)
    ids = [c["id"] for c in ap.provider_choices(store)]
    assert ids == ["grokbot", "waerhouse:Scout", "waerhouse:Boss Bot"]


def test_models_for_choice(tmp_path, bots):
    store = FakeStore(tmp_path, bots)
    got = ap.models_for_choice(store, "waerhouse:Scout", lister=lambda *a: ["grok-3", "grok-4"])
    assert got["models"] == ["grok-4", "grok-3"] and got["default"] == "grok-4"
    assert ap.models_for_choice(store, "waerhouse:Boss Bot")["models"] == ["grok-bot"]
    assert ap.models_for_choice(store, "grokbot")["models"][0] == "grok-bot"

    def fail(*_a):
        raise RuntimeError("offline")

    got = ap.models_for_choice(store, "waerhouse:Scout", lister=fail)
    assert got["models"] == ["grok-4"] and got["note"]
    assert ap.models_for_choice(store, "waerhouse:Nobody")["note"]


# --- gating ----------------------------------------------------------------------------------
@pytest.mark.parametrize("ps,extra,want", [
    ({"enabled": True, "provider": "waerhouse:Scout", "status": "ok"}, {}, True),
    ({"enabled": False, "provider": "waerhouse:Scout", "status": "ok"}, {}, False),
    ({"enabled": True, "provider": "grokbot", "status": "ok"}, {}, False),
    ({"enabled": True, "provider": "grokbot", "status": "ok"}, {"ai_picker_grokbot_bridge": True}, True),
    ({"enabled": False, "provider": "grokbot", "status": "ok"}, {"ai_picker_grokbot_bridge": True}, False),
    ({"enabled": True, "provider": "grokbot", "status": "missing"}, {}, False),
    ({"enabled": False, "provider": "grokbot", "status": "malformed"}, {}, False),
])
def test_gate(ps, extra, want):
    assert pa.gate(ps, extra)[0] is want


def _agent(store, reply=None):
    calls = {"cycles": 0}

    def cands(_session):
        return [{"mint": MINT_A, "symbol": "AAA"}, {"mint": MINT_B, "symbol": "BONK"}, {"mint": MINT_C, "symbol": "USDC"}]

    submitted = []

    def submit(settings, **p):
        submitted.append(p)
        return {"ok": True, "pick_id": f"aip_x_{len(submitted)}", "rc": 0, "error": ""}

    if reply is None:
        reply = json.dumps({"picks": [
            {"mint": MINT_A, "symbol": "AAA", "thesis": "good", "confidence": 0.7},
            {"mint": MINT_B, "symbol": "BONK", "thesis": "ok", "confidence": 0.5},
            {"mint": MINT_C, "symbol": "USDC", "thesis": "third", "confidence": 0.9},
        ]})
    asked = []

    def ask(agent, model, messages):
        asked.append((agent["name"], model, messages))
        calls["cycles"] += 1
        return reply

    clock = {"t": 1000.0}
    ag = pa.PickerAgent(store, session=object(), clock=lambda: clock["t"], ask=ask, submit=submit,
                        candidates=cands, log_dir=store.home)
    return ag, calls, submitted, asked, clock


def test_timer_gating_and_interval(tmp_path, bots, settings):
    store = FakeStore(tmp_path, bots)
    ap.write_settings(settings, enabled=True, provider="grokbot", model="")
    ag, calls, submitted, asked, clock = _agent(store)
    assert ag.tick() is None and calls["cycles"] == 0  # grokbot: Trading Boss picks

    ap.write_settings(settings, enabled=False, provider="waerhouse:Scout", model="")
    assert ag.tick() is None and calls["cycles"] == 0  # disabled

    ap.write_settings(settings, enabled=True, provider="waerhouse:Scout", model="grok-4-fast")
    res = ag.tick()
    assert res is not None and calls["cycles"] == 1
    assert asked[0][0] == "Scout" and asked[0][1] == "grok-4-fast"
    assert len(submitted) == 2  # at most 2 per cycle
    assert all(s["source"] == "waerhouse:Scout" and s["model"] == "grok-4-fast" for s in submitted)

    clock["t"] += 5 * 60
    assert ag.tick() is None and calls["cycles"] == 1  # not yet 15 min
    clock["t"] += 10 * 60
    assert ag.tick() is not None and calls["cycles"] == 2

    ap.write_settings(settings, enabled=True, provider="grokbot", model="")
    clock["t"] += 60 * 60
    assert ag.tick() is None and calls["cycles"] == 2  # switched back to grokbot
    log = (tmp_path / pa.LOG_FILE).read_text().splitlines()
    assert len(log) == 2


def test_cycle_model_defaults_to_agent_model(tmp_path, bots, settings):
    store = FakeStore(tmp_path, bots)
    ap.write_settings(settings, enabled=True, provider="waerhouse:scout", model="")
    ag, calls, submitted, asked, clock = _agent(store)
    ag.tick()
    assert asked[0][1] == "grok-4"


def test_cycle_missing_agent(tmp_path, bots, settings):
    store = FakeStore(tmp_path, bots)
    ap.write_settings(settings, enabled=True, provider="waerhouse:Ghost", model="")
    ag, calls, submitted, asked, clock = _agent(store)
    res = ag.tick()
    assert "not found" in res["error"] and not submitted


def test_parse_picks_filters():
    cands = [{"mint": MINT_A, "symbol": "AAA"}, {"mint": MINT_B, "symbol": "BONK"}]
    fence = "`" * 3
    text = "Sure! " + fence + "json\n" + json.dumps({"picks": [
        {"mint": "not-a-candidate-mint", "confidence": 0.9},
        {"mint": MINT_A, "confidence": 1.5},
        {"mint": MINT_B, "symbol": "BONK", "thesis": 'say "hi"', "confidence": 0.4},
        {"mint": MINT_B, "confidence": 0.4},
    ]}) + "\n" + fence
    picks = pa.parse_picks(text, cands)
    assert [p["mint"] for p in picks] == [MINT_B]
    assert '"' not in picks[0]["thesis"]
    assert pa.parse_picks("no json here", cands) == []


# --- command building / submitting -----------------------------------------------------------
def test_build_command(settings, bots):
    cmd = pa.build_add_pick_command(settings, mint=MINT_A, symbol="AAA", thesis="two  words",
                                    confidence=0.756, source="waerhouse:Scout", model="grok-4")
    py, script = pa.add_pick_paths(settings)
    assert cmd[:2] == [str(py), str(script)]
    assert script == pilot(bots) / "add_ai_pick.py"
    assert cmd[2:] == ["--mint", MINT_A, "--symbol", "AAA", "--thesis", "two words", "--confidence", "0.76",
                       "--source", "waerhouse:Scout", "--model", "grok-4"]


def test_windows_python_path(settings, monkeypatch, bots):
    monkeypatch.setattr(pa.os, "name", "nt")
    monkeypatch.setattr(pa.ap, "bots_root", lambda s: bots)
    py, _ = pa.add_pick_paths(settings)
    assert py == bots / ".venv" / "Scripts" / "python.exe"


class FakeProc:
    def __init__(self, rc, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_submit_runs_and_reads_pick_id(settings, bots):
    vdir = bots / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    vdir.mkdir(parents=True)
    (vdir / ("python.exe" if os.name == "nt" else "python")).write_text("")
    (pilot(bots) / "add_ai_pick.py").write_text("")
    seen = {}

    def runner(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return FakeProc(0, "aip_20261223T220000_abcd1234\n")

    res = pa.submit_pick(settings, mint=MINT_A, symbol="AAA", thesis="t", confidence=0.6,
                         source="waerhouse:Scout", model="m", runner=runner)
    assert res["ok"] and res["pick_id"] == "aip_20261223T220000_abcd1234"
    assert seen["cmd"][seen["cmd"].index("--source") + 1] == "waerhouse:Scout"
    if os.name == "nt":
        assert seen["kw"]["creationflags"] & 0x08000000

    res = pa.submit_pick(settings, mint=MINT_A, symbol="AAA", thesis="t", confidence=0.6,
                         source="s", model="", runner=lambda *a, **k: FakeProc(2, "", "ERROR: bad"))
    assert not res["ok"] and res["rc"] == 2

    called = []
    for bad in (dict(mint="bad", confidence=0.5), dict(mint=MINT_A, confidence=1.2)):
        res = pa.submit_pick(settings, symbol="A", thesis="t", source="s", model="",
                             runner=lambda *a, **k: called.append(1), **bad)
        assert not res["ok"]
    assert not called


def test_hidden_kwargs_windows_flag():
    from trade.winproc import hidden_kwargs

    assert hidden_kwargs(nt=True)["creationflags"] & 0x08000000


# --- picks and outcomes ----------------------------------------------------------------------
def _iso(minutes_ago, now):
    return (now - timedelta(minutes=minutes_ago)).astimezone(timezone(timedelta(hours=-5))).isoformat(timespec="seconds")


def write_samples(bots, now):
    d = pilot(bots)
    picks = [
        {"pick_id": "aip_1", "ts_et": _iso(90, now), "mint": MINT_A, "symbol": "AAA", "thesis": "t1",
         "confidence": 0.7, "source": "waerhouse:Scout", "model": "grok-4"},
        {"pick_id": "aip_2", "ts_et": _iso(60, now), "mint": MINT_B, "symbol": "BONK", "thesis": "t2",
         "confidence": 0.5, "source": "grokbot", "model": ""},
        {"pick_id": "aip_3", "ts_et": _iso(40, now), "mint": MINT_C, "symbol": "USDC", "thesis": "t3",
         "confidence": 0.6},
        {"pick_id": "aip_4", "ts_et": _iso(5, now), "mint": MINT_A, "symbol": "AAA", "thesis": "t4",
         "confidence": 0.8, "source": "waerhouse:Scout", "model": "grok-4"},
    ]
    d.joinpath(ap.PICKS_FILE).write_text("".join(json.dumps(p) + "\n" for p in picks) + "not json\n")
    d.joinpath(ap.PICKS_STATE_FILE).write_text(json.dumps({"consumed": {
        "aip_1": {"ts_et": _iso(88, now), "decision": "bought", "bought": True},
        "aip_2": {"ts_et": _iso(58, now), "decision": "rejected", "bought": False},
    }}))
    ledger = [
        {"type": "run", "run_id": "r1", "ts_et": _iso(87, now), "ai_picks": [
            {"pick_id": "aip_1", "mint": MINT_A, "decision": "bought", "reason": "all gates passed"}]},
        {"type": "entry", "ts_et": _iso(87, now), "mint": MINT_A, "source": "ai_pick", "pick_id": "aip_1",
         "pick_source": "waerhouse:Scout", "pick_model": "grok-4"},
        {"type": "run", "run_id": "r2", "ts_et": _iso(57, now), "ai_picks": [
            {"pick_id": "aip_2", "mint": MINT_B, "decision": "rejected", "reason": "liquidity $1200 < $8000"}]},
        {"type": "exit", "ts_et": _iso(30, now), "mint": MINT_A, "reason": "take_profit", "pnl_usd": 1.25,
         "source": "ai_pick", "pick_id": "aip_1", "pick_source": "waerhouse:Scout", "pick_model": "grok-4"},
        {"type": "run", "run_id": "r3", "ts_et": _iso(29, now), "ai_picks": []},
    ]
    d.joinpath(ap.LEDGER_FILE).write_text("".join(json.dumps(r) + "\n" for r in ledger))


def test_pick_outcome_join(settings, bots):
    now = datetime.now(timezone.utc)
    write_samples(bots, now)
    out = ap.picks_with_outcomes(settings, now=now)
    rows = {r["pick_id"]: r for r in out["picks"]}
    assert [r["pick_id"] for r in out["picks"]] == ["aip_4", "aip_3", "aip_2", "aip_1"]  # newest first
    assert rows["aip_1"]["decision"] == "bought" and rows["aip_1"]["reason"] == "all gates passed"
    assert rows["aip_1"]["outcome"] == "closed +1.25 USD" and rows["aip_1"]["pnl_usd"] == 1.25
    assert rows["aip_1"]["trades"][0]["pick_source"] == "waerhouse:Scout"
    assert rows["aip_2"]["decision"] == "rejected" and "liquidity" in rows["aip_2"]["reason"]
    assert rows["aip_3"]["decision"] == "expired"  # 40 min old, never consumed
    assert rows["aip_3"]["source"] == "grokbot"
    assert rows["aip_4"]["decision"] == "pending"
    assert all(out["files"].values())


def test_join_without_files(settings):
    out = ap.picks_with_outcomes(settings)
    assert out["picks"] == [] and not any(out["files"].values())


def test_join_consumed_without_run_record(settings, bots):
    now = datetime.now(timezone.utc)
    write_samples(bots, now)
    (pilot(bots) / ap.LEDGER_FILE).unlink()
    rows = {r["pick_id"]: r for r in ap.picks_with_outcomes(settings, now=now)["picks"]}
    assert rows["aip_2"]["decision"] == "rejected" and rows["aip_2"]["consumed"]


# --- service / desktop / phone -----------------------------------------------------------------
@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "wh_home"
    monkeypatch.setenv("TRADE_HOME", str(h))
    return h


def test_service_save_validates(home, bots):
    from trade.config import TradeStore as Store
    from trade import service

    st = Store()
    st.save_settings({"trading_bots_dir": str(bots)})
    with pytest.raises(ValueError):
        service.ai_picker_save({"enabled": "on", "provider": "grokbot"}, st)
    with pytest.raises(ValueError):
        service.ai_picker_save({"enabled": True, "provider": "waerhouse:NoSuchAgent"}, st)
    out = service.ai_picker_save({"enabled": True, "provider": "grokbot", "model": "grok-bot"}, st)
    assert out["settings"]["model"] == "grok-bot"
    assert out["picker"]["runs_here"] is False


def test_desktop_panel(home, bots, qtbot):
    from trade.config import TradeStore as Store
    from trade.ui.ai_picker_panel import AiPickerPanel

    Store().save_settings({"trading_bots_dir": str(bots)})
    write_samples(bots, datetime.now(timezone.utc))
    (pilot(bots) / ap.SETTINGS_FILE).write_text('{"enabled": true, "provider": "grokbot", "model": ""}')
    panel = AiPickerPanel()
    qtbot.addWidget(panel)
    assert panel.enabled_box.isChecked()
    assert panel.provider.currentData() == "grokbot"
    assert panel.table.rowCount() == 4
    panel.enabled_box.setChecked(False)
    panel.save()
    data = json.loads((pilot(bots) / ap.SETTINGS_FILE).read_text())
    assert data["enabled"] is False and data["provider"] == "grokbot"
    assert not panel.enabled_box.isChecked()
    panel.shutdown()


def test_phone_api_routes_exist():
    src = Path(__file__).resolve().parents[1] / "trade" / "server.py"
    text = src.read_text()
    assert '"/api/v1/trading/ai-picker"' in text and '"/api/v1/trading/ai-picker/models"' in text
