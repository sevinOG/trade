"""Standalone configuration and Store adapter for the Trade app."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18421

_CONFIG_KEYS = (
    "host",
    "port",
    "trading_enabled",
    "trading_feed_dir",
    "trading_status_path",
    "trading_events_path",
    "trading_bots_dir",
    "trading_research_shadows_path",
    "ai_picker_grokbot_bridge",
    "waerhouse_home",
)


def data_dir() -> Path:
    override = os.environ.get("TRADE_HOME", "").strip()
    if override:
        path = Path(override).expanduser()
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip() or str(Path.home() / "AppData" / "Local")
        path = Path(base) / "Trade"
    else:
        path = Path.home() / ".local" / "share" / "trade"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_settings() -> dict[str, Any]:
    port = DEFAULT_PORT
    env_port = os.environ.get("TRADE_PORT", "").strip()
    if env_port:
        try:
            port = int(env_port)
        except ValueError:
            port = DEFAULT_PORT
    return {
        "host": os.environ.get("TRADE_HOST", "").strip() or DEFAULT_HOST,
        "port": port,
        "trading_enabled": False,
        "trading_feed_dir": str(Path.home() / "trading_feed") if os.name == "nt" else "",
        "trading_status_path": "",
        "trading_events_path": "",
        "trading_bots_dir": str(Path(os.environ.get("USERPROFILE", "").strip() or Path.home()) / "trading_bots") if os.name == "nt" else "",
        "trading_research_shadows_path": "",
        "ai_picker_grokbot_bridge": False,
        "waerhouse_home": os.environ.get("WAERHOUSE_HOME", "").strip(),
    }


def base_url_from_settings(settings: dict[str, Any] | None = None) -> str:
    env_url = os.environ.get("TRADE_BASE_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    cfg = settings if isinstance(settings, dict) else TradeStore().settings()
    host = str(cfg.get("host") or DEFAULT_HOST).strip() or DEFAULT_HOST
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    try:
        port = int(cfg.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    return f"http://{host}:{port}"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".trade_cfg_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


class TradeStore:
    """Standalone settings store with optional read-only Waerhouse agent lookup."""

    def __init__(self, home: Path | str | None = None) -> None:
        self.home = Path(home).expanduser() if home is not None else data_dir()
        self.home.mkdir(parents=True, exist_ok=True)
        self.config_file = self.home / "trade_config.json"
        self._lock = threading.RLock()

    def _waerhouse_store(self):
        """Return a read-only Waerhouse Store when Waerhouse is installed, else None."""
        try:
            from waerhouse.store import Store as WhStore
        except Exception:
            return None
        wh_home = str(self._raw_settings().get("waerhouse_home") or "").strip()
        try:
            return WhStore(Path(wh_home).expanduser()) if wh_home else WhStore()
        except Exception:
            return None

    def _raw_settings(self) -> dict[str, Any]:
        base = default_settings()
        if self.config_file.is_file():
            try:
                loaded = json.loads(self.config_file.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    for key in _CONFIG_KEYS:
                        if key in loaded:
                            base[key] = loaded[key]
            except Exception:
                pass
        base["host"] = str(base.get("host") or DEFAULT_HOST).strip() or DEFAULT_HOST
        try:
            base["port"] = int(base.get("port") or DEFAULT_PORT)
        except (TypeError, ValueError):
            base["port"] = DEFAULT_PORT
        for key in (
            "trading_feed_dir",
            "trading_status_path",
            "trading_events_path",
            "trading_bots_dir",
            "trading_research_shadows_path",
            "waerhouse_home",
        ):
            base[key] = str(base.get(key) or "").strip()
        base["trading_enabled"] = bool(base.get("trading_enabled", False))
        base["ai_picker_grokbot_bridge"] = bool(base.get("ai_picker_grokbot_bridge"))
        return base

    def settings(self) -> dict[str, Any]:
        with self._lock:
            return self._raw_settings()

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self._raw_settings()
            for key in _CONFIG_KEYS:
                if key in (patch or {}):
                    current[key] = patch[key]
            _atomic_write_json(self.config_file, current)
            return self._raw_settings()

    def list_agents(self) -> list[dict[str, Any]]:
        wh = self._waerhouse_store()
        if wh is None:
            return []
        try:
            return list(wh.list_agents() or [])
        except Exception:
            return []

    def get_provider(self, provider_id: str) -> dict[str, Any] | None:
        wh = self._waerhouse_store()
        if wh is None:
            return None
        try:
            return wh.get_provider(provider_id)
        except Exception:
            return None
