# Trading event + status feed for Waerhouse — SPEC (schema v1)

The feed is **read-only**: it only reads bot files and writes its own output files. It has no endpoints, no trade buttons, no keys, and cannot control any bot.
All example values in this document are synthetic.

## 1. Files and where they live

| Where | File | Writer |
|---|---|---|
| Server | `<feed-dir>/status.json`, `<feed-dir>/events.jsonl` (+ `.1`…`.3` rotated) | `exporter.py --mode box`, every minute |
| Windows PC | `%USERPROFILE%\trading_feed\from_box\{status.json,events.jsonl}` | transport (see §6), synced copy of the server files |
| Windows PC | `%USERPROFILE%\trading_feed\pc\{status.json,events.jsonl}` | `exporter.py --mode pc-watchdog` |
| Windows PC | `%USERPROFILE%\trading_feed\{status.json,events.jsonl}` | `exporter.py --mode pc-merge` — **the files Waerhouse reads** |

`status.json` is written to a temp file in the same folder and then renamed (`os.replace`), so a reader never sees a partial file.
`events.jsonl` is append-only. When it grows past 5 MB it is rotated to `events.jsonl.1` (3 kept). Readers should tail it and handle rotation
(size shrinks / inode changes → reopen). Events are sorted by `ts` within each append.

## 2. status.json (schema 1)

```json
{
  "schema": 1,
  "updated_at": "2030-01-02T16:00:00Z",
  "components": {
    "sniper":       {"state": "ok|warn|down|off", "label": "…", "heartbeat_at": "ISO UTC or null", "detail": "…", "stale_after_s": 300},
    "watchdog":     { … },
    "stock_pilot":  { … },
    "paper_stock":  { … },
    "paper_crypto": { … }
  },
  "pnl": {
    "currency": "USD",
    "realized_today": 15.0,
    "unrealized": 0.0,
    "by_component": {
      "sniper": {
        "equity_usd": 520.0,
        "realized_today": 10.0,
        "unrealized": 0.0,
        "total": 20.0,
        "open_positions": 0,
        "armed": true,
        "killed": false,
        "cap_usd": 500.0,
        "live": true
      },
      "stock_pilot": {
        "equity_usd": 1010.0,
        "realized_today": 5.0,
        "unrealized": null,
        "total": 10.0,
        "open_positions": 2,
        "armed": true,
        "killed": false,
        "event_tilt": true,
        "cap_usd": 1000.0,
        "live": true
      },
      "paper_stock": {
        "equity_usd": 10050.0,
        "realized_today": 25.0,
        "unrealized": null,
        "total": 50.0,
        "open_positions": 2,
        "killed": false,
        "live": false
      },
      "paper_crypto": {
        "equity_usd": 2000.0,
        "realized_today": 0.0,
        "unrealized": null,
        "total": 0.0,
        "open_positions": 0,
        "armed": true,
        "killed": false,
        "halted": false,
        "live": false
      }
    }
  }
}
```

- All timestamps are ISO 8601 **UTC** with `Z`. Readers must ignore unknown fields (forward compatible).
- `pnl.realized_today` / `pnl.unrealized` = **live money only** (sniper + live stock pilot). The sniper's "today" is its
  day P&L (ET day, includes mark-to-market of SOL). Paper desks are only in `by_component`.
- Numbers that have no natural home (equity, open positions, armed/killed, caps) are in `pnl.by_component` and repeated in `detail` as text.
- `watchdog` in the **box** file is `"off"` with detail "reported by the PC-side exporter". The PC merge replaces it with the real PC value.

### Light mapping (Waerhouse)
| state | light | meaning |
|---|---|---|
| ok | green | running on schedule |
| warn | yellow | late, or degraded (e.g. missed one scheduled stock run, watchdog position flagged) |
| down | red | stopped / badly late, or the feed itself is stale |
| off | grey | intentionally not running: KILL file, disarmed, shutoff, halted, or reported elsewhere |

### Staleness rules
If the host pauses, `updated_at` stops advancing too.

| component | heartbeat source | ok | warn | down | stale_after_s |
|---|---|---|---|---|---|
| sniper | newest of state.json `last_run_et`, ledger mtime, `/tmp/memecoin_sniper.lock` mtime (cron touches it every minute, even when flat) | ≤ 5 min | 5–15 min | > 15 min | 300 |
| watchdog | newest of `watchdog_state.json` `last_run_et`/mtime, `watchdog.log`, `watchdog_ledger.jsonl` mtime (it writes state every minute, even with no tokens) | ≤ 5 min | 5–15 min | > 15 min | 300 |
| paper_crypto | `state/vc_paper.json` last mark (hourly :46, caught up by the 5-min monitor) | ≤ 15 min | 15–45 min | > 45 min | 900 |
| stock_pilot | state.json `last_run_et` / ledger mtime, compared with its schedule (weekdays 9:55 and 14:35 ET, 30 min grace, NYSE holidays skipped) | no due run missed | 1 missed | ≥ 2 missed | seconds from heartbeat until the next scheduled run + 30 min (covers nights, weekends, holidays) |
| paper_stock | latest of sqlite `runs`/`vt_eval` and `logs/bot.log` mtime vs schedule (weekdays 9:45, 9:50, 16:20 ET, 30 min grace) | none missed | 1–2 missed | ≥ 3 missed | same dynamic rule |

Because `stale_after_s` is dynamic for the stock components, a reader can apply "heartbeat older than stale_after_s → late" uniformly.
Whole-file rule: if `status.json.updated_at` is more than **120 s** old, Waerhouse shows the feed as down.
The PC merge applies the same rule to the box file: if the box `updated_at` is > 120 s old (or missing / wrong schema), the box components
(sniper, stock_pilot, paper_stock, paper_crypto) become `down` with detail "feed from box stale (…)". The watchdog is judged locally on the PC
(its PC status file older than 300 s → down).

## 3. events.jsonl (schema 1)

One JSON object per line:
```json
{"ts": "2030-01-02T12:45:00Z", "component": "sniper", "level": "trade", "msg": "Synthetic example: SELL FAKECOIN01 (take_profit +20%), P&L 2.00 USD (20.00%)", "type": "exit", "data": {"symbol": "FAKECOIN01", "side": "sell", "usd": 12.0, "pnl_usd": 2.0, "pnl_pct": 20.0, "reason": "take_profit +20%", "mint": "Fake1zZQDZ557C1GQKA1NnmaMF2pu8kApqa1NwYjSPF", "mode": "dry_run", "confirmed": true}}
```
- `component`: `sniper | watchdog | stock_pilot | paper_stock | paper_crypto | system`
- `level`: `info | warn | error | trade`
- `type` (optional extension) and `data` (optional). `data` keys come from an allowlist only: symbol, side, usd, pnl_usd, pnl_pct, qty, price,
  reason, mint, mode, decision, equity_usd, open_positions, confirmed, gap_min, component_state, shadow, slot, exit_code, held_min, chg_pct, window, signal, position.

What becomes an event:
| source | events |
|---|---|
| sniper `ledger.jsonl` | entry/exit (trade; warn if not confirmed), swap_failure (error), scan_source_error (warn), setup; routine "stood aside" runs are not emitted |
| sniper `shadow/close_call_outcomes.jsonl` | close-call outcome (info) |
| live stock `ledger.jsonl` | order_submitted, fill (trade), live run summary (info), refusals (warn), setup |
| live stock `logs/cron.log` | non-zero exit / traceback (error) |
| paper stock `ledger.sqlite` (read-only) | vt_orders / orders rows (trade), risk_events |
| paper shadows `event_tilt_ledger.jsonl`, `yield_filter_ledger.jsonl` | hypothetical trades, checks, daily summary |
| crypto `logs/cron.log` | job exit ≠ 0 / traceback (error); state changes in crypto position (trade) or halted flag |
| watchdog `watchdog_ledger.jsonl` / `watchdog.log` (PC) | exit (trade), sell_failed/error/unhandled (error), vanished, holding check, RPC/quote errors (warn) |
| exporter itself | status changes (ok→warn→down→off), heartbeat gaps ("sniper resumed after a 105 min gap"), transport stale/fresh (merge), exporter start |

Offsets: the exporter remembers a byte offset per source (and rowids for sqlite) in `.exporter_state.<mode>.json`, so reruns are idempotent.
If a source shrinks (rotation/truncation) its offset resets to 0. A partial last line is left for the next run.
The first run can backfill the last 7 days (`--since-days 7`).

## 4. Safety
- Sources are opened read-only (sqlite with `mode=ro`). Nothing in bot dirs, configs or crons is modified.
- Never reads `wallet/`, keypair, DPAPI or `.env` files. The sniper wallet public address is not needed and is not emitted.
- Free text is scrubbed: transaction signatures / base58 ≥ 64 chars, long hex, Alpaca-style key ids, long base64, and `secret=…`/`key:…` patterns are replaced with `[redacted]`.
- No network access, no listening ports, no control path.

## 5. Running it
Box (installed):
```
# TRADING_FEED BEGIN (read-only event/status feed for Waerhouse; see SPEC.md)
* * * * * /usr/bin/flock -n /tmp/trading_feed_cron.lock /usr/bin/timeout 55 "<feed-dir>/run_exporter.sh" # trading-feed
# TRADING_FEED END
```
Back up the crontab before installing; check this block is still present after a server restart.

Location independence: every path is configurable by `feed_config.<mode>.json` next to the script or CLI flags
(`--sniper-dir --sniper-lock --stock-live-dir --stock-paper-dir --crypto-paper-dir --watchdog-dir --out-dir`). If the bots move to an
always-on machine or cloud server, copy `exporter.py` + `run_exporter.sh` there, point the paths at the new locations, and add the same cron line.
Only the transport (§6) changes.

PC side (example): `%LOCALAPPDATA%\Trade\feed`
- `trading_feed_exporter.py` (same script), `feed_pc.ps1` (watchdog export → optional transport pull → merge),
  `register_feed_task.ps1` (scheduled task `TradingFeedPC`, every 1 min + at logon, hidden, same pattern as `SniperFailoverWatchdog`),
  `START_FEED_PC.txt`.
- Manual start (PowerShell, no `&&`):
  `powershell -NoProfile -ExecutionPolicy Bypass -File "%USERPROFILE%\sniper_watchdog\feed_pc.ps1"`
- PC output layout: `%USERPROFILE%\trading_feed\`. Deploying to the PC needs the user's go-ahead.

## 6. Transport: getting the box files onto the Windows PC

Constraints: the server may not be reachable from the internet. Transport should be one-way and read-only; Waerhouse desktop's own API serves the phone.

| option | how | pros | cons |
|---|---|---|---|
| A. Private repo, separate orphan branch `feed` (recommended) | Box pushes `status.json` + `events.jsonl` (or last ~500 lines) to branch `feed` every minute, as a single amended commit force-pushed (history stays at 1 commit). PC does `git fetch` + checkout of that branch every minute into `from_box`. | No new account or server; existing `gh`/git login on the box; repo stays private; tiny payload (status ~2.5 KB, events ~14 KB); branch is separate from `main`, so the backup script (which only touches `main`) is unaffected; works the same from a cloud host. | Needs a credential on the PC with read access to the repo (GitHub token / Git Credential Manager); ~1–2 min end-to-end delay; GitHub API rate limits are fine at 1/min. |
| B. Secret gist | Same idea with a secret gist. | Simple. | Secret gists are readable by anyone with the URL; mixes with other gist use; no advantage over A. |
| C. Tiny relay (e.g. small cloud function / object bucket with a write token for producers and read token for the PC) | Producers PUT files; PC GETs. | Lowest latency, clean auth separation. | New account/service to run and pay for; more to secure. |
| D. Tailscale / private tunnel between box and PC | PC pulls over the tailnet. | Direct. | The box's network may not allow it; more setup; still needs the PC online. |
| PC-local watchdog | Watchdog files are already on the PC; `pc-watchdog` reads them directly. | No transport needed. | Watchdog task only runs while the user is logged on (same limitation as the watchdog itself). |
| APK | Reads Waerhouse desktop's API, which serves the merged PC files. | No GitHub credentials on the phone. | Phone view depends on the PC/Waerhouse desktop being up. |

Recommendation: **A**, plus the PC-local watchdog read, merged on the PC. The transport pusher on the box and the puller on the PC are **not built**
(no relay, no branch created). Until transport exists, the PC `from_box` folder stays empty and the merged file shows the box components as
`down` "no status from box feed".

## 7. What Waerhouse needs to do
1. Read `%USERPROFILE%\trading_feed\status.json` and `events.jsonl` (merged PC files). Poll every 5–15 s; both are small.
2. Check `schema == 1`; if higher, still render known fields and show "newer feed schema".
3. Whole-file staleness: `updated_at` older than 120 s → feed down banner (component lights may be shown grey/last-known).
4. Per-component light from `state` (ok/warn/down/off → green/yellow/red/grey); optionally also flag a component if
   `now - heartbeat_at > stale_after_s` (stock components already carry a schedule-aware `stale_after_s`).
5. Event log: tail `events.jsonl`, newest first or last N lines; colour by `level`; handle rotation; show times in ET.
6. Serve the same data to the APK through Waerhouse desktop's API. No keys, no trade controls.
7. PC deployment of `feed_pc.ps1` / task `TradingFeedPC` and the transport pull step (option A) — to be agreed with the user.

## Addition

The trading owner is adding an explicit `pnl.by_component.sniper.mode`: `"armed" | "holding" | "off"` (schema stays 1).
Waerhouse uses `mode` when it is present and one of those three values. Otherwise it falls back to deriving the word:
off when `killed` is true or `armed` is false, holding when `open_positions` > 0, armed when `armed` is true.
