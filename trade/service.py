"""One place the desktop tab and the phone API use to read the trading feed. Read-only."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

from trade import feed

_lock = threading.RLock()
_tails: dict[str, feed.EventTail] = {}


def _settings(store=None) -> dict:
    if store is None:
        from trade.config import TradeStore as Store

        store = Store()
    try:
        return store.settings()
    except Exception:
        return {}


def _tail_for(path: Path | None) -> feed.EventTail:
    key = str(path) if path else ""
    with _lock:
        tail = _tails.get(key)
        if tail is None:
            tail = feed.EventTail(path)
            if len(_tails) > 8:
                _tails.clear()
            _tails[key] = tail
        return tail


def status_payload(store=None, settings: dict | None = None, now: datetime | None = None) -> dict:
    settings = settings if settings is not None else _settings(store)
    now = now or datetime.now(timezone.utc)
    if not settings.get("trading_enabled"):
        return {
            "enabled": False,
            "state": "off",
            "error": "Trading status is off. Turn it on in the Trading tab's Setup.",
            "components": [],
            "pnl": None,
            "server_time": feed.iso(now),
        }
    status_path, _ = feed.resolve_paths(settings)
    out = feed.read_status(status_path, now)
    out["enabled"] = True
    out["server_time"] = feed.iso(now)
    return out


def events_payload(
    store=None,
    settings: dict | None = None,
    *,
    since=None,
    generation=None,
    limit: int = 200,
) -> dict:
    settings = settings if settings is not None else _settings(store)
    if not settings.get("trading_enabled"):
        return {"enabled": False, "events": [], "cursor": -1, "generation": 0, "reset": False, "error": ""}
    _, events_path = feed.resolve_paths(settings)
    out = _tail_for(events_path).snapshot(limit=limit, since=since, generation=generation)
    out["enabled"] = True
    return out


def shadows_payload(store=None, settings: dict | None = None) -> dict:
    """Read-only research shadows. Missing or bad files become ``no data``."""
    from trade import shadows

    settings = settings if settings is not None else _settings(store)
    path = shadows.resolve_path(settings)
    return shadows.read_shadows(path)


def reset_for_tests() -> None:
    with _lock:
        _tails.clear()


# --- AI picker ---------------------------------------------------------------------------
def _store(store=None):
    if store is None:
        from trade.config import TradeStore as Store

        store = Store()
    return store


def ai_picker_payload(store=None, settings: dict | None = None, *, with_models: bool = False) -> dict:
    """Picker settings (read back from the file), provider choices, recent picks, picker status."""
    from trade import ai_picker, picker_agent

    store = _store(store)
    settings = settings if settings is not None else _settings(store)
    out = {
        "settings": ai_picker.read_settings(settings),
        "providers": ai_picker.provider_choices(store),
        "bots_dir": str(ai_picker.bots_root(settings) or ""),
        "picks": ai_picker.picks_with_outcomes(settings),
        "grokbot_bridge": bool(settings.get("ai_picker_grokbot_bridge")),
    }
    agent = picker_agent.current()
    if agent is not None:
        out["picker"] = agent.status()
    else:
        run, why = picker_agent.gate(out["settings"], settings)
        out["picker"] = {"runs_here": run, "reason": why, "interval_min": picker_agent.INTERVAL_S / 60,
                         "last_result": {}}
    if with_models:
        out["models"] = ai_picker.models_for_choice(store, out["settings"].get("provider"))
    return out


def ai_picker_models(provider: str, store=None) -> dict:
    from trade import ai_picker

    return ai_picker.models_for_choice(_store(store), provider)


def ai_picker_save(body: dict, store=None) -> dict:
    """Write the picker settings file. Only enabled/provider/model are taken from the body."""
    from trade import ai_picker

    store = _store(store)
    settings = _settings(store)
    if not isinstance(body, dict):
        raise ValueError("Send a JSON object.")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false.")
    provider = body.get("provider")
    provider = ai_picker.normalize_provider(provider)
    choices = {c["id"].lower() for c in ai_picker.provider_choices(store)}
    current = ai_picker.read_settings(settings).get("provider", "")
    if provider.lower() not in choices and provider.lower() != str(current).lower():
        raise ValueError("Unknown provider. Pick grokbot or a Waerhouse agent.")
    model = body.get("model", "")
    if not isinstance(model, str):
        raise ValueError("model must be text.")
    ai_picker.write_settings(settings, enabled=enabled, provider=provider, model=model)
    return ai_picker_payload(store, settings)
