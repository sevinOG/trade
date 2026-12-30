"""AI picker: settings file, provider choices, recent picks and their outcomes.

The memecoin pilot reads ``memecoin_pilot/ai_picker_settings.json``::

    {"enabled": bool, "provider": "grokbot" | "waerhouse:<agent name>", "model": str,
     "updated_ts": "<ISO-8601 America/New_York>"}

Waerhouse writes only that one file (atomically: temp file in the same folder, then os.replace).
Everything else in the trading_bots folder is only read: ``ai_picks.jsonl`` (picks),
``ai_picks_state.json`` (consumed pick ids) and ``ledger.jsonl`` (the sniper's ledger, whose run
records carry ``ai_picks: [{pick_id, mint, decision, reason}]`` and whose trade rows carry
``source="ai_pick"``, ``pick_id``, ``pick_source``, ``pick_model``).

Nothing here reads a wallet, keypair, .env or any secret, and nothing places trades.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

SETTINGS_FILE = "ai_picker_settings.json"
PICKS_FILE = "ai_picks.jsonl"
PICKS_STATE_FILE = "ai_picks_state.json"
LEDGER_FILE = "ledger.jsonl"
PILOT_DIR = "memecoin_pilot"

DEFAULT_BOTS_ROOT_NT = str(Path(os.environ.get("USERPROFILE", "").strip() or Path.home()) / "trading_bots")
GROKBOT = "grokbot"
WAERHOUSE_PREFIX = "waerhouse:"
PICK_MAX_AGE_MIN = 20.0

MAX_JSON_BYTES = 2_000_000
TAIL_BYTES = 6_000_000
RECENT_LIMIT = 30

_lock = threading.RLock()
_SECRET_WORDS = ("private_key", "secret", "seed", "mnemonic", "api_key", "password", "keypair")


# --- time ----------------------------------------------------------------------------------
def _eastern_tz(utc_moment: datetime):
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/New_York")
    except Exception:
        from trade.feed import _eastern_offset_hours

        return timezone(timedelta(hours=_eastern_offset_hours(utc_moment)))


def eastern_now(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    utc = now.astimezone(timezone.utc)
    return utc.astimezone(_eastern_tz(utc))


def parse_ts(value) -> datetime | None:
    """ISO string to aware datetime. A naive time is taken as America/New_York (the sniper's ts_et)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_eastern_tz(moment.replace(tzinfo=timezone.utc)))
    return moment


# --- paths ---------------------------------------------------------------------------------
def _path(text) -> Path:
    """Path for this OS; a Windows drive path stays a Windows path even when read elsewhere."""
    import ntpath

    text = str(text)
    if os.name != "nt" and (ntpath.splitdrive(text)[0] or chr(92) in text):
        from pathlib import PureWindowsPath

        return PureWindowsPath(text)  # type: ignore[return-value]
    return Path(text).expanduser()


def bots_root(settings: dict | None) -> Path | None:
    raw = str((settings or {}).get("trading_bots_dir") or "").strip()
    if raw:
        return _path(raw)
    if os.name == "nt":
        return Path(DEFAULT_BOTS_ROOT_NT)
    return None


def pilot_dir(settings: dict | None) -> Path | None:
    root = bots_root(settings)
    return root / PILOT_DIR if root else None


# --- settings file -------------------------------------------------------------------------
def normalize_provider(value) -> str:
    text = " ".join(str(value or "").split()) if not isinstance(value, (dict, list)) else ""
    if not text or text.lower() == GROKBOT:
        return GROKBOT
    if text.lower().startswith(WAERHOUSE_PREFIX):
        name = text[len(WAERHOUSE_PREFIX):].strip()
        if name:
            return WAERHOUSE_PREFIX + name[:80]
    raise ValueError('Provider must be "grokbot" or "waerhouse:<agent name>".')


def agent_name_of(provider: str) -> str:
    provider = str(provider or "")
    return provider[len(WAERHOUSE_PREFIX):].strip() if provider.lower().startswith(WAERHOUSE_PREFIX) else ""


def read_settings(settings: dict | None) -> dict:
    """Current picker settings as the pilot reads them. Never raises.

    Missing file -> enabled true, provider grokbot (the pilot's own default). Malformed -> disabled.
    """
    folder = pilot_dir(settings)
    out = {
        "exists": False,
        "enabled": True,
        "provider": GROKBOT,
        "model": "",
        "updated_ts": "",
        "status": "missing",
        "error": "",
        "path": str(folder / SETTINGS_FILE) if folder else "",
    }
    if folder is None:
        out.update(status="no_folder", error="Set the trading bots folder in the Trading tab's Setup.")
        return out
    path = folder / SETTINGS_FILE
    try:
        if not path.is_file():
            return out
        out["exists"] = True
        if path.stat().st_size > MAX_JSON_BYTES:
            raise ValueError("file too large")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("enabled"), bool):
            raise ValueError("not an object or 'enabled' is not a boolean")
        provider = data.get("provider", GROKBOT)
        provider = GROKBOT if provider is None or str(provider).strip() == "" else str(provider).strip()
        out.update(
            enabled=data["enabled"],
            provider=provider,
            model=str(data.get("model") or ""),
            updated_ts=str(data.get("updated_ts") or ""),
            status="ok",
        )
    except Exception as exc:
        out.update(enabled=False, status="malformed",
                   error=f"Settings file unreadable ({type(exc).__name__}); the pilot treats it as off.")
    return out


def write_settings(settings: dict | None, *, enabled: bool, provider: str, model: str,
                   now: datetime | None = None) -> dict:
    """Atomically write ai_picker_settings.json. Returns the settings read back."""
    folder = pilot_dir(settings)
    if folder is None:
        raise ValueError("Set the trading bots folder in the Trading tab's Setup.")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false.")
    provider = normalize_provider(provider)
    model = " ".join(str(model or "").split())[:120]
    if not folder.is_dir():
        raise ValueError(f"Trading bots folder not found: {folder}")
    payload = {
        "enabled": enabled,
        "provider": provider,
        "model": model,
        "updated_ts": eastern_now(now).isoformat(timespec="seconds"),
    }
    path = folder / SETTINGS_FILE
    with _lock:
        fd, tmp = tempfile.mkstemp(prefix="." + SETTINGS_FILE + ".", suffix=".tmp", dir=str(folder))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return read_settings(settings)


# --- provider choices ----------------------------------------------------------------------
def provider_choices(store) -> list[dict]:
    """[{"id": "grokbot", "label": "Grok Bot"}, {"id": "waerhouse:<name>", "label": ...}]"""
    out = [{"id": GROKBOT, "label": "Grok Bot (Trading Boss)"}]
    try:
        agents = store.list_agents()
    except Exception:
        agents = []
    seen = set()
    for row in agents:
        name = str(row.get("name") or "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({"id": WAERHOUSE_PREFIX + name, "label": f"Waerhouse: {name}",
                    "agent_id": str(row.get("id") or "")})
    return out


def find_agent(store, name: str) -> dict | None:
    want = str(name or "").strip().lower()
    if not want:
        return None
    try:
        agents = store.list_agents()
    except Exception:
        return None
    for row in agents:
        if str(row.get("name") or "").strip().lower() == want:
            return row
    return None


def provider_kind(store, agent: dict) -> tuple[str, dict]:
    profile = None
    try:
        profile = store.get_provider(str(agent.get("provider_id") or ""))
    except Exception:
        profile = None
    profile = profile or {"kind": "xai"}
    return str(profile.get("kind") or "xai"), dict(profile)


def models_for_choice(store, provider: str, *, lister=None) -> dict:
    """Models the chosen picker provider offers. Never raises; falls back to the agent's own model."""
    provider = str(provider or GROKBOT).strip() or GROKBOT
    out = {"provider": provider, "models": [], "default": "", "kind": "", "note": ""}
    if provider == GROKBOT:
        models = ["grok-bot"]
        try:
            from waerhouse.bridge import bots

            for bot in bots.list_bots(getattr(store, "home", None)):
                name = str(bot.get("name") or "").strip()
                if name and name not in models:
                    models.append(name)
        except Exception:
            pass
        out.update(models=models, kind="bridge")
        return out
    name = agent_name_of(provider)
    agent = find_agent(store, name)
    if agent is None:
        out["note"] = f'No Waerhouse agent named "{name}".'
        return out
    kind, profile = provider_kind(store, agent)
    out["kind"] = kind
    own = str(agent.get("model") or "").strip()
    out["default"] = own
    if kind == "bridge":
        models = ["grok-bot"]
    else:
        models = []
        try:
            models = list((lister or _list_models)(store, agent, profile) or [])
        except Exception as exc:
            out["note"] = f"Could not list models ({type(exc).__name__}); showing the agent's own model."
    clean: list[str] = []
    for m in ([own] if own else []) + [str(x) for x in models]:
        m = m.strip()
        if m and m not in clean:
            clean.append(m)
    out["models"] = clean[:300]
    return out


def _secrets():
    from waerhouse.secrets import Secrets

    return Secrets()


def build_agent_provider(store, agent: dict):
    """The provider object an agent chats through (same key rules as rooms). Never logs keys."""
    import requests

    from waerhouse import agent_keys
    from waerhouse.providers.base import build_provider

    kind, profile = provider_kind(store, agent)
    profile["id"] = agent.get("provider_id") or ""
    key = ""
    if agent.get("provider_id"):
        try:
            key = agent_keys.effective_key(agent, profile, _secrets())
        except Exception:
            key = ""
    if kind == "bridge" and agent.get("bridge_bot"):
        try:
            from waerhouse.bridge import bots

            bot = bots.get_bot(agent["bridge_bot"], store.home)
            if bot is not None:
                profile["base_url"] = bot["url"]
                key = bots.bot_key(bot["id"], _secrets()) if bot.get("key_set") else ""
        except Exception:
            pass
    if kind == "llamacpp":
        try:
            settings = store.settings()
            models_dir = str(settings.get("models_dir") or "").strip()
            if models_dir:
                profile["models_dir"] = models_dir
            from waerhouse.providers.llamacpp_server import keep_alive_from_settings

            profile["keep_alive_s"] = keep_alive_from_settings(settings)
        except Exception:
            pass
    provider = build_provider(profile, key, requests.Session())
    try:
        provider.home = store.home
    except Exception:
        pass
    return kind, provider


def _list_models(store, agent: dict, profile: dict) -> list[str]:
    _kind, provider = build_agent_provider(store, agent)
    return list(provider.list_models() or [])


# --- picks and outcomes (read-only) --------------------------------------------------------
def _read_json(path: Path):
    try:
        if not path.is_file() or path.stat().st_size > MAX_JSON_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _tail_lines(path: Path, max_bytes: int = TAIL_BYTES) -> list[str]:
    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
                handle.readline()
            data = handle.read()
    except OSError:
        return []
    return data.decode("utf-8", errors="replace").splitlines()


def _clean(value, limit: int = 300) -> str:
    if value is None:
        return ""
    text = str(value)
    if any(word in text.lower() for word in _SECRET_WORDS):
        return "[hidden]"
    return " ".join(text.split())[:limit]


def read_picks(folder: Path) -> list[dict]:
    picks = []
    for line in _tail_lines(folder / PICKS_FILE):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        pid = str(row.get("pick_id") or "").strip()
        mint = str(row.get("mint") or "").strip()
        if not pid or not mint:
            continue
        conf = row.get("confidence")
        try:
            conf = float(conf) if conf is not None and not isinstance(conf, bool) else None
        except (TypeError, ValueError):
            conf = None
        picks.append({
            "pick_id": pid[:80],
            "ts_et": _clean(row.get("ts_et"), 40),
            "mint": mint[:64],
            "symbol": _clean(row.get("symbol"), 32),
            "thesis": _clean(row.get("thesis"), 300),
            "confidence": conf,
            "source": _clean(row.get("source"), 64) or GROKBOT,
            "model": _clean(row.get("model"), 64),
        })
    return picks


def read_consumed(folder: Path) -> dict:
    data = _read_json(folder / PICKS_STATE_FILE)
    consumed = data.get("consumed") if isinstance(data, dict) else None
    return consumed if isinstance(consumed, dict) else {}


def read_ledger(folder: Path) -> tuple[dict, dict]:
    """(decisions by pick_id from run records, trade rows by pick_id)."""
    decisions: dict[str, dict] = {}
    trades: dict[str, list] = {}
    for line in _tail_lines(folder / LEDGER_FILE):
        if "pick_id" not in line and "ai_picks" not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        ts = _clean(row.get("ts_et"), 40)
        if row.get("type") == "run" and isinstance(row.get("ai_picks"), list):
            for item in row["ai_picks"]:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("pick_id") or "").strip()
                if not pid:
                    continue
                decisions[pid] = {
                    "decision": _clean(item.get("decision"), 60),
                    "reason": _clean(item.get("reason"), 400),
                    "run_id": _clean(row.get("run_id"), 40),
                    "ts_et": ts,
                }
            continue
        pid = str(row.get("pick_id") or "").strip()
        if not pid:
            continue
        entry = {
            "type": _clean(row.get("type") or row.get("event") or row.get("action"), 40),
            "ts_et": ts,
            "source": _clean(row.get("source"), 40),
            "pick_source": _clean(row.get("pick_source"), 64),
            "pick_model": _clean(row.get("pick_model"), 64),
        }
        if isinstance(row.get("confirmed"), bool):
            entry["confirmed"] = row["confirmed"]
        for key in ("pnl_usd", "pnl_sol", "sol_out", "usd_out", "exit_reason", "reason"):
            if key in row and not isinstance(row.get(key), (dict, list)):
                entry[key] = row.get(key) if isinstance(row.get(key), (int, float)) and not isinstance(row.get(key), bool) else _clean(row.get(key), 120)
        trades.setdefault(pid, []).append(entry)
    return decisions, trades


_EXIT_WORDS = re.compile(r"sell|exit|close|write_?off|stop|take_profit|trail", re.I)


def picks_with_outcomes(settings: dict | None, *, now: datetime | None = None, limit: int = RECENT_LIMIT) -> dict:
    folder = pilot_dir(settings)
    out = {"picks": [], "files": {}, "error": ""}
    if folder is None:
        out["error"] = "Trading bots folder not set."
        return out
    for name in (PICKS_FILE, PICKS_STATE_FILE, LEDGER_FILE):
        out["files"][name] = (folder / name).is_file()
    picks = read_picks(folder)
    consumed = read_consumed(folder)
    decisions, trades = read_ledger(folder)
    now = now or datetime.now(timezone.utc)
    rows = []
    for pick in reversed(picks[-limit * 3:]):
        pid = pick["pick_id"]
        moment = parse_ts(pick["ts_et"])
        age_min = (now - moment).total_seconds() / 60.0 if moment else None
        row = dict(pick)
        row["age_min"] = round(age_min, 1) if age_min is not None else None
        decided = decisions.get(pid)
        cons = consumed.get(pid) if isinstance(consumed.get(pid), dict) else ({} if pid in consumed else None)
        row["consumed"] = cons is not None
        if decided:
            row["decision"] = decided["decision"]
            row["reason"] = decided["reason"]
            row["decided_at"] = decided["ts_et"]
        elif cons is not None:
            row["decision"] = _clean(cons.get("decision"), 60) or "consumed"
            row["reason"] = ""
            row["decided_at"] = _clean(cons.get("ts_et"), 40)
        elif age_min is not None and age_min >= PICK_MAX_AGE_MIN:
            row["decision"] = "expired"
            row["reason"] = f"not evaluated within {int(PICK_MAX_AGE_MIN)} min"
            row["decided_at"] = ""
        else:
            row["decision"] = "pending"
            row["reason"] = "waiting for the next sniper run"
            row["decided_at"] = ""
        trows = trades.get(pid, [])
        row["trades"] = trows[-6:]
        exits = [t for t in trows if _EXIT_WORDS.search(str(t.get("type") or ""))]
        pnl = None
        for t in reversed(exits):
            if isinstance(t.get("pnl_usd"), (int, float)):
                pnl = float(t["pnl_usd"])
                break
        row["pnl_usd"] = pnl
        if exits:
            row["outcome"] = "closed" + (f" {pnl:+.2f} USD" if pnl is not None else "")
        elif trows:
            opened = [t for t in trows if t.get("type") == "entry"]
            failed = opened and all(t.get("confirmed") is False for t in opened)
            row["outcome"] = "buy failed" if failed else ("position opened" if opened else row["decision"])
        else:
            row["outcome"] = row["decision"]
        rows.append(row)
        if len(rows) >= limit:
            break
    out["picks"] = rows
    return out
