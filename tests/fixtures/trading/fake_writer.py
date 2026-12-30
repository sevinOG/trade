"""Tiny fake trading feed writer for demos and tests. Writes no real data and trades nothing.

    python tests/fixtures/trading/fake_writer.py FOLDER [--interval 10] [--once] [--rotate-bytes N]

Writes FOLDER/status.json atomically (temp file + os.replace) and appends to FOLDER/events.jsonl,
in the shape of SPEC.md (schema 1, per-component stale_after_s).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def status(step: int) -> dict:
    t = now_iso()
    holding = step % 4 in (2, 3)
    return {
        "schema": 1,
        "updated_at": t,
        "components": {
            "sniper": {"state": "ok", "label": "Memecoin sniper (synthetic example, $500 cap)", "heartbeat_at": t,
                       "stale_after_s": 300, "detail": "1 open" if holding else "0 open"},
            "watchdog": {"state": "ok", "label": "PC failover watchdog (exits only)", "heartbeat_at": t,
                         "stale_after_s": 300, "detail": "last check ok"},
            "stock_pilot": {"state": "ok", "label": "Stock pilot (synthetic example, $1000 cap)", "heartbeat_at": t,
                            "stale_after_s": 60000, "detail": "within band"},
            "paper_stock": {"state": "ok", "label": "Paper stock desk", "heartbeat_at": t,
                            "stale_after_s": 60000, "detail": "paper only"},
            "paper_crypto": {"state": "warn" if step % 5 == 4 else "ok", "label": "Paper crypto desk",
                             "heartbeat_at": t, "stale_after_s": 900, "detail": "paper only"},
        },
        "pnl": {
            "currency": "USD",
            "realized_today": round(15.0 + step * 0.5, 2),
            "unrealized": 0.0,
            "by_component": {
                "sniper": {"equity_usd": 520.0, "realized_today": 10.0, "unrealized": 0.0, "total": 20.0,
                           "open_positions": 1 if holding else 0, "armed": True, "killed": False, "live": True},
                "stock_pilot": {"equity_usd": 1010.0, "realized_today": 5.0, "unrealized": None, "total": 10.0,
                                "open_positions": 2, "armed": True, "live": True},
            },
        },
    }


def write_status(folder: Path, data: dict) -> None:
    tmp = folder / f".status.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, folder / "status.json")


def append_event(folder: Path, event: dict) -> None:
    with open(folder / "events.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(event) + "\n")


MESSAGES = [
    ("sniper", "trade", "BUY DEMO for $5.00 (filters)", "entry"),
    ("sniper", "trade", "SELL DEMO (take_profit +20%), P&L $1.00 (20.00%)", "exit"),
    ("watchdog", "info", "watchdog check ok", "holding_check"),
    ("stock_pilot", "info", "live run summary", "run"),
    ("paper_crypto", "warn", "price feed slow, retrying", "scan_source_error"),
]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder")
    parser.add_argument("--interval", type=float, default=10.0)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--rotate-bytes", type=int, default=0, help="rotate events.jsonl when it grows past N bytes")
    args = parser.parse_args(argv)
    folder = Path(args.folder)
    folder.mkdir(parents=True, exist_ok=True)
    step = 0
    try:
        while True:
            write_status(folder, status(step))
            comp, level, msg, kind = MESSAGES[step % len(MESSAGES)]
            append_event(folder, {"ts": now_iso(), "component": comp, "level": level, "msg": msg, "type": kind})
            log = folder / "events.jsonl"
            if args.rotate_bytes and log.exists() and log.stat().st_size > args.rotate_bytes:
                os.replace(log, folder / "events.jsonl.1")
            step += 1
            if args.once:
                return 0
            time.sleep(max(0.5, args.interval))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
