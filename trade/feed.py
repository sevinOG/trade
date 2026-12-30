"""Read-only view of the trading service's feed files (status.json and events.jsonl).

The trading service is a separate program in a private folder. It writes two files, and
Waerhouse only reads them:

- status.json, rewritten atomically about every 10 s::

    {"schema": 1, "updated_at": "<ISO8601 UTC>",
     "components": {"<name>": {"state": "ok|warn|down|off", "label": str,
                               "heartbeat_at": "<ISO8601>", "stale_after_s": int, "detail": str}},
     "pnl": {"currency": "USD", "realized_today": num, "unrealized": num, "by_component": {...}}}

- events.jsonl, append-only, one JSON object per line::

    {"ts": "<ISO8601>", "component": str, "level": "info|warn|error|trade", "msg": str, "data": {}}

The parser tolerates unknown fields, fills defaults for missing or odd fields, and skips a bad
line. Nothing here writes to the feed, starts a process, or knows about wallets, keys or orders.
"""

from __future__ import annotations

import json
import math
import os
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATUS_FILE = "status.json"
EVENTS_FILE = "events.jsonl"

FILE_STALE_S = 120.0  # top-level updated_at older than this means the whole feed is down
DEFAULT_COMPONENT_STALE_S = 120.0  # used when a component has no stale_after_s
MAX_STATUS_BYTES = 1_000_000
MAX_LINE_BYTES = 16_384
READ_CHUNK = 65_536
FIRST_READ_BYTES = 4_000_000  # on the first read of a big log, start this far from the end

STATES = ("ok", "warn", "down", "off")
SNIPER_MODES = ("armed", "holding", "off")
LEVELS = ("info", "warn", "error", "trade")

# Shown first, in this order; any other component follows alphabetically.
KNOWN_COMPONENTS = (
    ("sniper", "Sniper"),
    ("watchdog", "Exit watchdog"),
    ("stock_pilot", "Live stock pilot"),
    ("paper_stock", "Paper stock desk"),
    ("paper_crypto", "Paper crypto desk"),
)
_KNOWN_LABELS = dict(KNOWN_COMPONENTS)

_SECRET_WORDS = ("private_key", "secret", "seed", "mnemonic", "api_key", "password", "keypair")


def parse_ts(value) -> datetime | None:
    """ISO8601 string to an aware UTC datetime. Naive times are taken as UTC. None if unreadable."""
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
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def iso(moment: datetime | None) -> str | None:
    return moment.isoformat().replace("+00:00", "Z") if moment else None


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, str):
        try:
            out = float(value.strip())
        except ValueError:
            return None
        return out if math.isfinite(out) else None
    return None


def _text(value, limit: int = 500) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        try:
            value = json.dumps(value, ensure_ascii=False)
        except Exception:
            value = str(value)
    return str(value)[:limit]


def _strip_secrets(value, depth: int = 0):
    """Drop keys that look like secrets, in case a writer ever puts one in the feed."""
    if depth > 6:
        return None
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            low = str(key).lower()
            if any(word in low for word in _SECRET_WORDS):
                continue
            out[str(key)] = _strip_secrets(item, depth + 1)
        return out
    if isinstance(value, list):
        return [_strip_secrets(item, depth + 1) for item in value[:200]]
    if isinstance(value, str):
        return value[:2000]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:2000]


def resolve_paths(settings: dict) -> tuple[Path | None, Path | None]:
    """(status path, events path) from settings. A feed folder fills in the default file names."""
    settings = settings or {}
    folder = str(settings.get("trading_feed_dir") or "").strip()
    status = str(settings.get("trading_status_path") or "").strip()
    events = str(settings.get("trading_events_path") or "").strip()
    base = Path(folder).expanduser() if folder else None
    status_path = Path(status).expanduser() if status else (base / STATUS_FILE if base else None)
    events_path = Path(events).expanduser() if events else (base / EVENTS_FILE if base else None)
    return status_path, events_path


def normalize_component(name: str, raw, now: datetime, pnl_row: dict | None = None) -> dict:
    raw = raw if isinstance(raw, dict) else {"state": raw} if isinstance(raw, str) else {}
    state = str(raw.get("state") or "").strip().lower()
    reported = state if state in STATES else "unknown"
    heartbeat = parse_ts(raw.get("heartbeat_at"))
    stale_after = _num(raw.get("stale_after_s"))
    if stale_after is None or stale_after <= 0:
        stale_after = DEFAULT_COMPONENT_STALE_S
    hb_age = (now - heartbeat).total_seconds() if heartbeat else None
    # A component that says "off" is off on purpose (for example outside market hours).
    stale = reported != "off" and (hb_age is None or hb_age > stale_after)
    if stale:
        effective = "down"
    elif reported == "unknown":
        effective = "warn"
    else:
        effective = reported
    known = {"state", "label", "heartbeat_at", "stale_after_s", "detail", "name"}
    mode = ""
    explicit = str((pnl_row or {}).get("mode") or "").strip().lower() if name == "sniper" else ""
    if explicit in SNIPER_MODES:
        # The exporter's own word wins when it is one of armed | holding | off.
        mode = explicit
    elif name == "sniper" and effective != "off" and pnl_row:
        if isinstance(pnl_row.get("armed"), bool) or pnl_row.get("open_positions") is not None:
            if pnl_row.get("killed") is True or pnl_row.get("armed") is False:
                mode = "off"
            elif (_num(pnl_row.get("open_positions")) or 0) > 0:
                mode = "holding"
            elif pnl_row.get("armed") is True:
                mode = "armed"
    extra = {k: v for k, v in raw.items() if k not in known}
    return {
        "name": name,
        "label": _text(raw.get("label"), 120) or _KNOWN_LABELS.get(name, name.replace("_", " ").capitalize()),
        "state": effective,
        "reported_state": reported,
        "stale": stale,
        "heartbeat_at": iso(heartbeat),
        "heartbeat_age_s": round(hb_age, 1) if hb_age is not None else None,
        "stale_after_s": stale_after,
        "detail": _text(raw.get("detail")),
        "mode": mode,
        "extra": _strip_secrets(extra),
    }


def normalize_pnl(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    by = raw.get("by_component")
    by_out: dict = {}
    if isinstance(by, dict):
        for name, item in by.items():
            if isinstance(item, dict):
                row = {
                    "realized_today": _num(item.get("realized_today")),
                    "unrealized": _num(item.get("unrealized")),
                }
                for key in ("equity_usd", "total", "open_positions", "cap_usd"):
                    if key in item:
                        row[key] = _num(item.get(key))
                if isinstance(item.get("mode"), str):
                    row["mode"] = item["mode"].strip().lower()[:20]
                for key in ("armed", "killed", "halted", "live", "event_tilt"):
                    if isinstance(item.get(key), bool):
                        row[key] = item[key]
                by_out[str(name)] = row
            else:
                by_out[str(name)] = {"realized_today": _num(item), "unrealized": None}
    return {
        "currency": _text(raw.get("currency"), 12) or "USD",
        "realized_today": _num(raw.get("realized_today")),
        "unrealized": _num(raw.get("unrealized")),
        "by_component": by_out,
    }


def read_status(path: Path | None, now: datetime | None = None) -> dict:
    """Normalized status. Never raises. Top-level ``state``: missing|unreadable|stale|ok|warn|down."""
    now = now or datetime.now(timezone.utc)
    out = {
        "state": "missing",
        "path": str(path) if path else "",
        "error": "",
        "schema": None,
        "schema_note": "",
        "updated_at": None,
        "updated_age_s": None,
        "file_stale": False,
        "components": [],
        "pnl": None,
        "extra": {},
    }
    if path is None:
        out["error"] = "No status file is configured."
        return out
    try:
        with open(path, "rb") as handle:
            blob = handle.read(MAX_STATUS_BYTES + 1)
        if len(blob) > MAX_STATUS_BYTES:
            raise ValueError("too large")
        raw = json.loads(blob.decode("utf-8-sig"))
    except FileNotFoundError:
        out["error"] = "status.json was not found."
        return out
    except (OSError, ValueError) as exc:
        out["state"] = "unreadable"
        out["error"] = f"status.json could not be read ({type(exc).__name__})."
        return out
    if not isinstance(raw, dict):
        out["state"] = "unreadable"
        out["error"] = "status.json is not a JSON object."
        return out
    out["schema"] = raw.get("schema") if isinstance(raw.get("schema"), (int, str)) else None
    out["schema_note"] = ""
    try:
        if out["schema"] is not None and int(out["schema"]) > 1:
            out["schema_note"] = f"Newer feed schema ({out['schema']}); showing the fields this version knows."
    except (TypeError, ValueError):
        pass
    updated = parse_ts(raw.get("updated_at"))
    age = (now - updated).total_seconds() if updated else None
    out["updated_at"] = iso(updated)
    out["updated_age_s"] = round(age, 1) if age is not None else None
    file_stale = age is None or age > FILE_STALE_S
    out["file_stale"] = file_stale
    pnl = normalize_pnl(raw.get("pnl"))
    by = (pnl or {}).get("by_component") or {}
    comps = raw.get("components")
    items: list[dict] = []
    if isinstance(comps, dict):
        for name, item in comps.items():
            items.append(normalize_component(str(name), item, now, by.get(str(name))))
    elif isinstance(comps, list):
        for item in comps:
            if isinstance(item, dict) and item.get("name"):
                items.append(normalize_component(str(item["name"]), item, now, by.get(str(item["name"]))))
    order = {name: i for i, (name, _) in enumerate(KNOWN_COMPONENTS)}
    items.sort(key=lambda c: (order.get(c["name"], len(order)), c["name"]))
    if file_stale:
        for comp in items:
            if comp["state"] != "off":
                comp["state"] = "down"
                comp["stale"] = True
    out["components"] = items
    out["pnl"] = pnl
    known = {"schema", "updated_at", "components", "pnl"}
    out["extra"] = _strip_secrets({k: v for k, v in raw.items() if k not in known})
    if file_stale:
        out["state"] = "stale"
        out["error"] = (
            "The feed has not been updated for over 2 minutes." if updated else "status.json has no readable updated_at."
        )
    else:
        states = [c["state"] for c in items if c["state"] != "off"]
        if "down" in states:
            out["state"] = "down"
        elif "warn" in states:
            out["state"] = "warn"
        else:
            out["state"] = "ok"
    return out


def parse_event(line, offset: int) -> dict | None:
    if isinstance(line, bytes):
        line = line.decode("utf-8", errors="replace")
    line = line.strip()
    if not line:
        return None
    try:
        raw = json.loads(line)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    level = str(raw.get("level") or "info").strip().lower()
    moment = parse_ts(raw.get("ts"))
    data = raw.get("data")
    msg = raw.get("msg")
    if msg is None:
        msg = raw.get("message")
    return {
        "id": int(offset),
        "ts": iso(moment) if moment else _text(raw.get("ts"), 40),
        "component": _text(raw.get("component"), 60),
        "level": level if level in LEVELS else (level[:20] or "info"),
        "msg": _text(msg, 2000),
        "type": _text(raw.get("type"), 60),
        "data": _strip_secrets(data) if isinstance(data, (dict, list)) else None,
    }


class EventTail:
    """Tails an append-only JSONL file and keeps the last ``keep`` events.

    Reads only bytes added since the last call. A partial last line waits for its newline.
    Truncation (the file shrank) and rotation (the path points at a new file, or the file was
    removed and recreated) start a new generation. Each event ``id`` is its byte offset in the
    current generation.
    """

    def __init__(self, path, keep: int = 500):
        self.path = Path(path) if path else None
        self.keep = max(1, int(keep))
        self._events: deque[dict] = deque(maxlen=self.keep)
        self._offset = 0
        self._partial = b""
        self._ident = None
        self._generation = 0
        self._opened = False
        self._lock = threading.Lock()
        self.error = ""

    @property
    def generation(self) -> int:
        return self._generation

    def _reset(self) -> None:
        self._events.clear()
        self._offset = 0
        self._partial = b""

    def poll(self) -> list[dict]:
        with self._lock:
            self._poll()
            return list(self._events)

    def _poll(self) -> None:
        if self.path is None:
            self.error = "No events file is configured."
            return
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            if self._opened:
                self._ident = ("gone",)
            self.error = "events.jsonl was not found."
            return
        except OSError as exc:
            self.error = f"events.jsonl could not be read ({type(exc).__name__})."
            return
        if st.st_ino:
            ident = (st.st_dev, st.st_ino)
        else:  # some Windows filesystems report inode 0; creation time tells files apart
            ident = ("ctime", getattr(st, "st_birthtime", None) or st.st_ctime)
        rotated = False
        if self._opened:
            if self._ident == ("gone",):
                rotated = True
            elif ident[0] != "size" and self._ident != ident:
                rotated = True
            elif st.st_size < self._offset:
                rotated = True
        if rotated:
            self._reset()
            self._generation += 1
        self._opened = True
        self._ident = ident
        self.error = ""
        if st.st_size == self._offset:
            return
        try:
            with open(self.path, "rb") as handle:
                skip_first = False
                if self._offset == 0 and not self._partial and st.st_size > FIRST_READ_BYTES:
                    self._offset = st.st_size - FIRST_READ_BYTES
                    skip_first = True
                handle.seek(self._offset)
                buf_start = self._offset - len(self._partial)
                buf = self._partial
                while True:
                    chunk = handle.read(READ_CHUNK)
                    if not chunk:
                        break
                    buf += chunk
                    self._offset += len(chunk)
        except OSError as exc:
            self.error = f"events.jsonl could not be read ({type(exc).__name__})."
            return
        parts = buf.split(b"\n")
        self._partial = parts.pop()
        if len(self._partial) > MAX_LINE_BYTES * 4:
            self._partial = b""  # a runaway line without a newline
        pos = buf_start
        for index, part in enumerate(parts):
            line_start = pos
            pos += len(part) + 1
            if skip_first and index == 0:
                continue
            event = parse_event(part[:MAX_LINE_BYTES], line_start)
            if event is not None:
                self._events.append(event)

    def snapshot(self, limit: int = 200, since: int | None = None, generation: int | None = None) -> dict:
        """Last ``limit`` events, or events after ``since`` (an id from an earlier snapshot)."""
        events = self.poll()
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 200
        limit = max(1, min(limit, self.keep))
        reset = False
        cursor_in = None
        if since is not None:
            try:
                cursor_in = int(since)
            except (TypeError, ValueError):
                cursor_in = None
        if cursor_in is not None:
            if generation is not None and generation != self._generation:
                reset = True
            elif cursor_in > self._offset:
                reset = True  # cursor from a file that no longer exists in this form
            if not reset:
                events = [e for e in events if e["id"] > cursor_in]
        events = events[-limit:]
        if events:
            cursor = events[-1]["id"]
        elif cursor_in is not None and not reset:
            cursor = cursor_in
        else:
            cursor = -1
        return {
            "events": events,
            "cursor": cursor,
            "generation": self._generation,
            "reset": reset,
            "error": self.error,
            "path": str(self.path) if self.path else "",
        }


def format_age(seconds) -> str:
    if seconds is None:
        return "never"
    seconds = max(0.0, float(seconds))
    if seconds < 90:
        return f"{int(seconds)} s ago"
    if seconds < 5400:
        return f"{int(seconds // 60)} min ago"
    if seconds < 172800:
        return f"{seconds / 3600:.1f} h ago"
    return f"{seconds / 86400:.1f} d ago"


def to_eastern(value) -> str:
    """ISO UTC timestamp -> 'YYYY-MM-DD HH:MM:SS ET'. Unreadable values are returned as given."""
    moment = parse_ts(value)
    if moment is None:
        return _text(value, 40).replace("T", " ").replace("Z", "")
    try:
        from zoneinfo import ZoneInfo

        local = moment.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        # Windows without the tzdata package: US Eastern with DST rules (2007+).
        local = moment + timedelta(hours=_eastern_offset_hours(moment))
    return local.strftime("%Y-%m-%d %H:%M:%S ET")


def _eastern_offset_hours(moment: datetime) -> int:
    from datetime import timedelta as _td

    year = moment.year
    march = datetime(year, 3, 8, 7, tzinfo=timezone.utc)
    march += _td(days=(6 - march.weekday()) % 7)  # second Sunday of March, 02:00 EST = 07:00 UTC
    nov = datetime(year, 11, 1, 6, tzinfo=timezone.utc)
    nov += _td(days=(6 - nov.weekday()) % 7)  # first Sunday of November, 02:00 EDT = 06:00 UTC
    return -4 if march <= moment < nov else -5
