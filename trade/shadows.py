"""Read-only view of research_shadows.json (schema_version 1).

The file is written atomically by three external jobs. Top level:

    schema_version, updated_ts (America/New_York),
    sniper_research, kalshi_weather_shadow, smallcap_shadows

Inner shapes are read defensively: missing or extra fields are fine, and a
missing section is reported as ``no data``. A missing or unreadable file
returns state ``no data`` and never raises.

Nothing here writes the file, holds keys, or places trades.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

from trade.feed import _strip_secrets, _text

SHADOWS_FILE = "research_shadows.json"
DASHBOARD_DIR = "_dashboard"
MAX_BYTES = 2_000_000
SCHEMA_VERSION = 1
# Research jobs rewrite the file on their own cadence. Older than this is stale.
STALE_AFTER_S = 15 * 60
LAST_REJECTIONS = 20

SNIPER_KEYS = (
    "candidates_today",
    "candidates_7d",
    "rejection_counts_today",
    "rejection_counts_7d",
    "hq_pass_today",
    "hq_pass_7d",
    "last_20_rejections",
)
KALSHI_KEYS = (
    "open_positions_count",
    "open_positions",
    "today_pnl_usd",
    "today_baseline_pnl_usd",
    "cumulative_pnl_usd",
    "cumulative_baseline_pnl_usd",
    "settled_trades",
    "wins",
    "last_scan_ts",
    "last_settle_ts",
)
SMALLCAP_KEYS = ("original_shadow", "variant_rvol_pullback", "spy_benchmark")
SMALLCAP_LABELS = {
    "original_shadow": "Original shadow",
    "variant_rvol_pullback": "RVOL pullback variant",
    "spy_benchmark": "SPY benchmark",
}
_METRIC_KEYS = (
    "pnl_usd",
    "today_pnl_usd",
    "cumulative_pnl_usd",
    "equity_usd",
    "return_pct",
    "today_return_pct",
    "cumulative_return_pct",
    "open_positions_count",
    "trades",
    "wins",
)


def resolve_path(settings: dict | None) -> Path | None:
    """Configured file, else ``<trading_bots>/_dashboard/research_shadows.json``."""
    settings = settings or {}
    explicit = str(settings.get("trading_research_shadows_path") or "").strip()
    if explicit:
        return Path(explicit).expanduser()
    from trade.ai_picker import bots_root

    root = bots_root(settings)
    if root is None:
        return None
    return Path(root) / DASHBOARD_DIR / SHADOWS_FILE


def parse_updated_ts(value) -> datetime | None:
    """``updated_ts`` is an ET timestamp. Naive values are America/New_York."""
    from trade.ai_picker import parse_ts

    return parse_ts(value)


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


def _int(value):
    number = _num(value)
    if number is None:
        return None
    return int(number)


def _count_map(raw) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in raw.items():
        count = _int(value)
        if count is None:
            continue
        name = str(key).strip()
        if name:
            out[name] = count
    return out


def _rejections(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw[:LAST_REJECTIONS]:
        if isinstance(item, dict):
            rows.append(_strip_secrets(item))
        elif item not in (None, ""):
            rows.append({"reason": _text(item, 200)})
    return rows


def _section_missing(name: str, label: str) -> dict:
    return {"name": name, "label": label, "present": False, "state": "no data"}


def parse_sniper(raw) -> dict:
    label = "Sniper research"
    if not isinstance(raw, dict):
        return _section_missing("sniper_research", label)
    today = _count_map(raw.get("rejection_counts_today"))
    week = _count_map(raw.get("rejection_counts_7d"))
    filters = sorted(set(today) | set(week))
    known = set(SNIPER_KEYS)
    extra = _strip_secrets({k: v for k, v in raw.items() if k not in known})
    present = any(key in raw for key in SNIPER_KEYS)
    if not present:
        return _section_missing("sniper_research", label)
    return {
        "name": "sniper_research",
        "label": label,
        "present": True,
        "state": "ok",
        "candidates_today": _int(raw.get("candidates_today")),
        "candidates_7d": _int(raw.get("candidates_7d")),
        "hq_pass_today": _int(raw.get("hq_pass_today")),
        "hq_pass_7d": _int(raw.get("hq_pass_7d")),
        "rejection_counts_today": today,
        "rejection_counts_7d": week,
        "filters": filters,
        "last_20_rejections": _rejections(raw.get("last_20_rejections")),
        "extra": extra,
    }


def parse_kalshi(raw) -> dict:
    label = "Kalshi weather paper shadow"
    if not isinstance(raw, dict):
        return _section_missing("kalshi_weather_shadow", label)
    known = set(KALSHI_KEYS)
    extra = _strip_secrets({k: v for k, v in raw.items() if k not in known})
    present = any(key in raw for key in KALSHI_KEYS)
    if not present:
        return _section_missing("kalshi_weather_shadow", label)
    positions = raw.get("open_positions")
    if isinstance(positions, list):
        positions = [_strip_secrets(item) if isinstance(item, (dict, list)) else item for item in positions[:50]]
    else:
        positions = []
    return {
        "name": "kalshi_weather_shadow",
        "label": label,
        "present": True,
        "state": "ok",
        "open_positions_count": _int(raw.get("open_positions_count")),
        "open_positions": positions,
        "today_pnl_usd": _num(raw.get("today_pnl_usd")),
        "today_baseline_pnl_usd": _num(raw.get("today_baseline_pnl_usd")),
        "cumulative_pnl_usd": _num(raw.get("cumulative_pnl_usd")),
        "cumulative_baseline_pnl_usd": _num(raw.get("cumulative_baseline_pnl_usd")),
        "settled_trades": _int(raw.get("settled_trades")),
        "wins": _int(raw.get("wins")),
        "last_scan_ts": _text(raw.get("last_scan_ts"), 40) or None,
        "last_settle_ts": _text(raw.get("last_settle_ts"), 40) or None,
        "extra": extra,
    }


def _shadow_metrics(raw) -> dict:
    """Pull whatever numeric P&L-like fields a small-cap sleeve happens to have."""
    if raw is None:
        return {"present": False, "state": "no data", "metrics": {}, "summary": "no data"}
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = _num(raw)
        return {
            "present": True,
            "state": "ok",
            "metrics": {"value": value},
            "summary": f"{value:g}" if value is not None else "no data",
        }
    if not isinstance(raw, dict):
        return {
            "present": True,
            "state": "ok",
            "metrics": {},
            "summary": _text(raw, 120) or "ok",
            "extra": {},
        }
    metrics = {}
    for key in _METRIC_KEYS:
        if key in raw:
            number = _num(raw.get(key))
            if number is not None:
                metrics[key] = number
    extra = _strip_secrets({k: v for k, v in raw.items() if k not in _METRIC_KEYS})
    bits = []
    for key in (
        "cumulative_pnl_usd",
        "pnl_usd",
        "today_pnl_usd",
        "cumulative_return_pct",
        "return_pct",
        "equity_usd",
    ):
        if key in metrics:
            bits.append(f"{key}={metrics[key]:g}")
    if not bits:
        bits.append(f"{len(raw)} field(s)")
    return {
        "present": True,
        "state": "ok",
        "metrics": metrics,
        "summary": ", ".join(bits),
        "extra": extra,
    }


def parse_smallcap(raw) -> dict:
    label = "Small-cap shadows"
    if not isinstance(raw, dict):
        return _section_missing("smallcap_shadows", label)
    sleeves = {}
    any_present = False
    for key in SMALLCAP_KEYS:
        sleeve = _shadow_metrics(raw.get(key) if key in raw else None)
        sleeve["name"] = key
        sleeve["label"] = SMALLCAP_LABELS[key]
        sleeves[key] = sleeve
        if sleeve.get("present"):
            any_present = True
    extra = _strip_secrets({k: v for k, v in raw.items() if k not in SMALLCAP_KEYS})
    if not any_present and not extra:
        return _section_missing("smallcap_shadows", label)
    return {
        "name": "smallcap_shadows",
        "label": label,
        "present": True,
        "state": "ok",
        "sleeves": sleeves,
        "extra": extra,
    }


def _age_s(updated: datetime | None, now: datetime) -> float | None:
    if updated is None:
        return None
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return (now - updated.astimezone(timezone.utc)).total_seconds()


def read_shadows(path: Path | None, now: datetime | None = None) -> dict:
    """Normalized shadows. Never raises. ``state`` is ``no data`` or ``ok``."""
    now = now or datetime.now(timezone.utc)
    out = {
        "state": "no data",
        "path": str(path) if path else "",
        "error": "no data",
        "schema_version": None,
        "schema_note": "",
        "updated_ts": None,
        "updated_age_s": None,
        "stale": False,
        "stale_hint": "",
        "sniper_research": _section_missing("sniper_research", "Sniper research"),
        "kalshi_weather_shadow": _section_missing("kalshi_weather_shadow", "Kalshi weather paper shadow"),
        "smallcap_shadows": _section_missing("smallcap_shadows", "Small-cap shadows"),
        "extra": {},
    }
    if path is None:
        return out
    try:
        with open(path, "rb") as handle:
            blob = handle.read(MAX_BYTES + 1)
        if len(blob) > MAX_BYTES:
            raise ValueError("too large")
        raw = json.loads(blob.decode("utf-8-sig"))
    except FileNotFoundError:
        return out
    except (OSError, ValueError):
        return out
    if not isinstance(raw, dict):
        return out

    schema = raw.get("schema_version", raw.get("schema"))
    out["schema_version"] = schema if isinstance(schema, (int, str)) else None
    try:
        if out["schema_version"] is not None and int(out["schema_version"]) > SCHEMA_VERSION:
            out["schema_note"] = (
                f"Newer shadows schema ({out['schema_version']}); showing the fields this version knows."
            )
    except (TypeError, ValueError):
        pass

    updated_raw = raw.get("updated_ts", raw.get("updated_at"))
    updated = parse_updated_ts(updated_raw) if updated_raw not in (None, "") else None
    out["updated_ts"] = str(updated_raw) if updated_raw not in (None, "") else None
    age = _age_s(updated, now)
    out["updated_age_s"] = round(age, 1) if age is not None else None
    if updated is None:
        out["stale"] = True
        out["stale_hint"] = "updated_ts is missing or unreadable."
    elif age is not None and age > STALE_AFTER_S:
        out["stale"] = True
        out["stale_hint"] = "Research shadows look stale (updated more than 15 minutes ago)."
    else:
        out["stale"] = False
        out["stale_hint"] = ""

    out["sniper_research"] = parse_sniper(raw.get("sniper_research"))
    out["kalshi_weather_shadow"] = parse_kalshi(raw.get("kalshi_weather_shadow"))
    out["smallcap_shadows"] = parse_smallcap(raw.get("smallcap_shadows"))
    known = {
        "schema_version",
        "schema",
        "updated_ts",
        "updated_at",
        "sniper_research",
        "kalshi_weather_shadow",
        "smallcap_shadows",
    }
    out["extra"] = _strip_secrets({k: v for k, v in raw.items() if k not in known})
    out["state"] = "ok"
    out["error"] = ""
    return out


def format_lines(payload: dict) -> list[str]:
    """Plain-text fallback. Missing/bad files are ``no data``."""
    if not payload or payload.get("state") != "ok":
        return ["no data"]
    lines = []
    if payload.get("updated_ts"):
        lines.append(f"updated {payload['updated_ts']}")
    if payload.get("stale_hint"):
        lines.append(str(payload["stale_hint"]))
    sniper = payload.get("sniper_research") or {}
    if not sniper.get("present"):
        lines.append("Sniper research: no data")
    else:
        lines.append(
            "Sniper research: "
            f"candidates today {sniper.get('candidates_today')}, "
            f"HQ pass today {sniper.get('hq_pass_today')}"
        )
    kalshi = payload.get("kalshi_weather_shadow") or {}
    if not kalshi.get("present"):
        lines.append("Kalshi weather paper shadow: no data")
    else:
        lines.append(
            "Kalshi weather paper shadow: "
            f"today {kalshi.get('today_pnl_usd')} vs baseline {kalshi.get('today_baseline_pnl_usd')}"
        )
    small = payload.get("smallcap_shadows") or {}
    if not small.get("present"):
        lines.append("Small-cap shadows: no data")
    else:
        sleeves = small.get("sleeves") or {}
        for key in SMALLCAP_KEYS:
            sleeve = sleeves.get(key) or {}
            lines.append(f"{sleeve.get('label') or key}: {sleeve.get('summary') or 'no data'}")
    return lines or ["no data"]


def rejection_chart_rows(sniper: dict | None) -> list[tuple[str, int, int]]:
    """``(filter, today, 7d)`` rows for the rejection chart. Empty if no data."""
    sniper = sniper or {}
    if not sniper.get("present"):
        return []
    today = sniper.get("rejection_counts_today") or {}
    week = sniper.get("rejection_counts_7d") or {}
    rows = []
    for name in sniper.get("filters") or sorted(set(today) | set(week)):
        rows.append((str(name), int(today.get(name) or 0), int(week.get(name) or 0)))
    return rows
