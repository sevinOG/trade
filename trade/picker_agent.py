"""Waerhouse picker agent: every ~15 min, while the AI picker is on AND its provider is a
``waerhouse:<agent>``, ask that agent's provider/model to review Solana memecoin candidates and
submit at most 1-2 picks through the pilot's ``add_ai_pick.py``.

- Candidates come from DexScreener's public API (latest token profiles and boosts, Solana only),
  plus holder spread / creator info from RugCheck's public report when it answers.
- The model gets no tools: it only returns JSON picks, which are validated here.
- Picks are submitted by running
  ``<bots>/.venv/Scripts/python.exe <bots>/memecoin_pilot/add_ai_pick.py --mint ... --source waerhouse:<agent> --model ...``
  hidden (CREATE_NO_WINDOW on Windows).
- When the provider is "grokbot" Waerhouse never runs the picker (Trading Boss does its own check).
  ``ai_picker_grokbot_bridge`` (off by default) optionally routes the same prompt through a Grok Bot
  bridge agent instead.

Never reads a wallet, keypair, .env or any secret. Never trades.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from trade import ai_picker as ap

INTERVAL_S = 15 * 60
TICK_S = 30
MAX_PICKS_PER_CYCLE = 2
MAX_CANDIDATES = 12
SUBMIT_TIMEOUT_S = 60
MODEL_TIMEOUT_NOTE = ""
LOG_FILE = "ai_picker_runs.jsonl"  # in WAERHOUSE_HOME, not in trading_bots

DEX_PROFILES = "https://api.dexscreener.com/token-profiles/latest/v1"
DEX_BOOSTS = "https://api.dexscreener.com/token-boosts/latest/v1"
DEX_TOKENS = "https://api.dexscreener.com/tokens/v1/solana/{mints}"
RUGCHECK = "https://api.rugcheck.xyz/v1/tokens/{mint}/report"

B58 = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")


def valid_mint(mint: str) -> bool:
    mint = str(mint or "").strip()
    return 32 <= len(mint) <= 44 and set(mint) <= B58


# --- gating --------------------------------------------------------------------------------
def gate(picker_settings: dict, waerhouse_settings: dict | None = None) -> tuple[bool, str]:
    """(should the Waerhouse picker run, why). Only enabled + a waerhouse:<agent> provider."""
    if picker_settings.get("status") in ("malformed", "no_folder"):
        return False, picker_settings.get("error") or "settings unreadable"
    if not picker_settings.get("enabled"):
        return False, "AI picker is off"
    provider = str(picker_settings.get("provider") or ap.GROKBOT).strip()
    if provider.startswith(ap.WAERHOUSE_PREFIX) and ap.agent_name_of(provider):
        return True, ""
    if provider == ap.GROKBOT:
        if (waerhouse_settings or {}).get("ai_picker_grokbot_bridge"):
            return True, "grokbot via bridge"
        return False, "provider is grokbot: Trading Boss picks"
    return False, f"unknown provider {provider[:60]}"


# --- command -------------------------------------------------------------------------------
def add_pick_paths(settings: dict | None) -> tuple[Path, Path] | tuple[None, None]:
    root = ap.bots_root(settings)
    if root is None:
        return None, None
    windows = os.name == "nt" or type(root).__name__ == "PureWindowsPath" or "PureWindowsPath" in [c.__name__ for c in type(root).__mro__]
    python = root / ".venv" / ("Scripts/python.exe" if windows else "bin/python")
    return python, root / ap.PILOT_DIR / "add_ai_pick.py"


def build_add_pick_command(settings: dict | None, *, mint: str, symbol: str, thesis: str, confidence: float,
                          source: str, model: str) -> list[str]:
    python, script = add_pick_paths(settings)
    if python is None:
        raise ValueError("Trading bots folder not set.")
    return [
        str(python), str(script),
        "--mint", str(mint).strip(),
        "--symbol", clean_symbol(symbol),
        "--thesis", clean_thesis(thesis),
        "--confidence", f"{float(confidence):.2f}",
        "--source", str(source).strip(),
        "--model", str(model or "").strip()[:64],
    ]


def clean_symbol(symbol) -> str:
    text = re.sub(r"[^A-Za-z0-9._$-]", "", str(symbol or ""))[:32]
    return text or "UNKNOWN"


def clean_thesis(thesis) -> str:
    text = " ".join(str(thesis or "").split())
    text = text.replace('"', "'")
    return text[:300] or "no thesis"


def submit_pick(settings: dict | None, *, mint: str, symbol: str, thesis: str, confidence: float,
                source: str, model: str, runner=subprocess.run) -> dict:
    """Run add_ai_pick.py hidden. Returns {ok, pick_id, rc, error}."""
    from trade.winproc import hidden_kwargs

    if not valid_mint(mint):
        return {"ok": False, "pick_id": "", "rc": None, "error": "bad mint"}
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        return {"ok": False, "pick_id": "", "rc": None, "error": "bad confidence"}
    if not 0.0 <= confidence <= 1.0:
        return {"ok": False, "pick_id": "", "rc": None, "error": "confidence outside 0..1"}
    cmd = build_add_pick_command(settings, mint=mint, symbol=symbol, thesis=thesis, confidence=confidence,
                                 source=source, model=model)
    if not Path(cmd[1]).is_file():
        return {"ok": False, "pick_id": "", "rc": None, "error": "add_ai_pick.py not found"}
    if not Path(cmd[0]).is_file():
        return {"ok": False, "pick_id": "", "rc": None, "error": "trading_bots venv python not found"}
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=SUBMIT_TIMEOUT_S,
                      stdin=subprocess.DEVNULL, **hidden_kwargs())
    except Exception as exc:
        return {"ok": False, "pick_id": "", "rc": None, "error": f"{type(exc).__name__}"}
    rc = proc.returncode
    out = (proc.stdout or "").strip().splitlines()
    pick_id = out[-1].strip() if out else ""
    if rc == 0 and pick_id.startswith("aip_"):
        return {"ok": True, "pick_id": pick_id, "rc": rc, "error": ""}
    err = (proc.stderr or "").strip()[:200]
    return {"ok": False, "pick_id": "", "rc": rc, "error": err or f"exit {rc}"}


# --- candidates ----------------------------------------------------------------------------
def _get_json(session, url: str, timeout: float = 12):
    resp = session.get(url, timeout=timeout, headers={"Accept": "application/json",
                                                     "User-Agent": "Waerhouse-AI-Picker/1"})
    resp.raise_for_status()
    return resp.json()


def _num(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def fetch_candidates(session, *, limit: int = MAX_CANDIDATES, with_holders: bool = True) -> list[dict]:
    mints: list[str] = []
    notes: dict[str, str] = {}
    for url, tag in ((DEX_BOOSTS, "boosted"), (DEX_PROFILES, "profile")):
        try:
            data = _get_json(session, url)
        except Exception:
            continue
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict) or str(row.get("chainId") or "") != "solana":
                continue
            mint = str(row.get("tokenAddress") or "").strip()
            if valid_mint(mint) and mint not in mints:
                mints.append(mint)
                notes[mint] = tag
    mints = mints[: limit * 2]
    if not mints:
        return []
    pairs = []
    try:
        pairs = _get_json(session, DEX_TOKENS.format(mints=",".join(mints)))
    except Exception:
        pairs = []
    best: dict[str, dict] = {}
    for p in pairs if isinstance(pairs, list) else []:
        if not isinstance(p, dict):
            continue
        mint = str((p.get("baseToken") or {}).get("address") or "")
        liq = _num((p.get("liquidity") or {}).get("usd")) or 0
        if mint in mints and (mint not in best or liq > (_num((best[mint].get("liquidity") or {}).get("usd")) or 0)):
            best[mint] = p
    now_ms = time.time() * 1000
    out = []
    for mint in mints:
        p = best.get(mint)
        if not p:
            continue
        created = _num(p.get("pairCreatedAt"))
        tx = (p.get("txns") or {}).get("h1") or {}
        out.append({
            "mint": mint,
            "symbol": str((p.get("baseToken") or {}).get("symbol") or "")[:32],
            "name": str((p.get("baseToken") or {}).get("name") or "")[:60],
            "dex": str(p.get("dexId") or ""),
            "seen_as": notes.get(mint, ""),
            "price_usd": _num(p.get("priceUsd")),
            "liquidity_usd": _num((p.get("liquidity") or {}).get("usd")),
            "market_cap": _num(p.get("marketCap")),
            "fdv": _num(p.get("fdv")),
            "volume_h1": _num((p.get("volume") or {}).get("h1")),
            "volume_h24": _num((p.get("volume") or {}).get("h24")),
            "change_m5": _num((p.get("priceChange") or {}).get("m5")),
            "change_h1": _num((p.get("priceChange") or {}).get("h1")),
            "change_h24": _num((p.get("priceChange") or {}).get("h24")),
            "buys_h1": tx.get("buys"),
            "sells_h1": tx.get("sells"),
            "age_hours": round((now_ms - created) / 3_600_000, 1) if created else None,
            "socials": len(((p.get("info") or {}).get("socials")) or []),
        })
        if len(out) >= limit:
            break
    if with_holders:
        for c in out:
            try:
                rep = _get_json(session, RUGCHECK.format(mint=c["mint"]), timeout=8)
            except Exception:
                continue
            if not isinstance(rep, dict):
                continue
            top = rep.get("topHolders") or []
            pcts = [_num(h.get("pct")) or 0 for h in top if isinstance(h, dict)]
            c["holders_total"] = rep.get("totalHolders")
            c["top10_holder_pct"] = round(sum(sorted(pcts, reverse=True)[:10]), 1) if pcts else None
            c["creator_balance"] = rep.get("creatorBalance")
            c["mint_authority"] = bool(rep.get("mintAuthority"))
            c["freeze_authority"] = bool(rep.get("freezeAuthority"))
            c["rugcheck_score"] = rep.get("score_normalised", rep.get("score"))
            risks = rep.get("risks") or []
            c["risks"] = [str(r.get("name"))[:60] for r in risks if isinstance(r, dict)][:6]
    return out


def x_chatter(candidates: list[dict]) -> dict:
    """X chatter lookup. Waerhouse has no X API tool, so this is left out unless one is added."""
    return {}


# --- prompt / reply ------------------------------------------------------------------------
SYSTEM = (
    "You are a careful Solana memecoin scout for a small automated pilot. Review the candidates and "
    "choose at most 2 worth a small speculative buy in the next 20 minutes. Prefer real liquidity, "
    "balanced buying, spread-out holders (low top-10 share), no mint/freeze authority, and an active "
    "dev that has not dumped. Skip anything that looks like a rug or a paid-hype pump. "
    "Picking nothing is fine. Reply with ONLY JSON: "
    '{"picks": [{"mint": "...", "symbol": "...", "thesis": "short reason", "confidence": 0.0-1.0}]}'
)


def build_messages(candidates: list[dict], recent: list[dict], chatter: dict | None = None) -> list[dict]:
    body = {
        "candidates": candidates,
        "recent_picks": [{k: r.get(k) for k in ("symbol", "mint", "decision", "outcome", "source")} for r in recent[:10]],
    }
    if chatter:
        body["x_chatter"] = chatter
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps(body, ensure_ascii=False, default=str)},
    ]


def parse_picks(text: str, candidates: list[dict], max_picks: int = MAX_PICKS_PER_CYCLE) -> list[dict]:
    """Picks from the model's reply. Only mints from the candidate list, valid confidence, no repeats."""
    text = str(text or "")
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                data = json.loads(match.group(0))
            except ValueError:
                data = None
    if isinstance(data, list):
        data = {"picks": data}
    if not isinstance(data, dict) or not isinstance(data.get("picks"), list):
        return []
    allowed = {c["mint"]: c for c in candidates}
    out, seen = [], set()
    for item in data["picks"]:
        if not isinstance(item, dict):
            continue
        mint = str(item.get("mint") or "").strip()
        if mint not in allowed or mint in seen or not valid_mint(mint):
            continue
        try:
            conf = float(item.get("confidence"))
        except (TypeError, ValueError):
            continue
        if not 0.0 <= conf <= 1.0:
            continue
        seen.add(mint)
        out.append({
            "mint": mint,
            "symbol": clean_symbol(item.get("symbol") or allowed[mint].get("symbol")),
            "thesis": clean_thesis(item.get("thesis")),
            "confidence": conf,
        })
        if len(out) >= max_picks:
            break
    return out


# --- the agent -----------------------------------------------------------------------------
class PickerAgent:
    def __init__(self, store, *, interval_s: float = INTERVAL_S, session=None, clock=time.time,
                 ask=None, submit=None, candidates=None, log_dir: Path | None = None):
        self.store = store
        self.interval_s = float(interval_s)
        self._session = session
        self.clock = clock
        self._ask = ask
        self._submit = submit or submit_pick
        self._candidates = candidates or fetch_candidates
        self.log_dir = log_dir
        self.last_cycle = 0.0
        self.last_result: dict = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._busy = threading.Lock()

    # settings
    def _settings(self) -> dict:
        try:
            return self.store.settings()
        except Exception:
            return {}

    def session(self):
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def status(self) -> dict:
        settings = self._settings()
        ps = ap.read_settings(settings)
        run, why = gate(ps, settings)
        nxt = None
        if run and self.last_cycle:
            nxt = max(0.0, self.last_cycle + self.interval_s - self.clock())
        return {
            "runs_here": run,
            "reason": why,
            "interval_min": round(self.interval_s / 60, 1),
            "last_cycle_ts": datetime.fromtimestamp(self.last_cycle, timezone.utc).isoformat() if self.last_cycle else "",
            "next_cycle_in_s": round(nxt) if nxt is not None else None,
            "last_result": self.last_result,
        }

    def tick(self, now: float | None = None) -> dict | None:
        """Called by the timer. Runs a cycle when gated on and the interval has passed."""
        now = self.clock() if now is None else now
        settings = self._settings()
        run, _why = gate(ap.read_settings(settings), settings)
        if not run:
            return None
        if self.last_cycle and now - self.last_cycle < self.interval_s:
            return None
        if not self._busy.acquire(blocking=False):
            return None
        try:
            self.last_cycle = now
            self.last_result = self.run_cycle()
            return self.last_result
        finally:
            self._busy.release()

    def run_cycle(self) -> dict:
        settings = self._settings()
        ps = ap.read_settings(settings)
        result = {"ts": ap.eastern_now().isoformat(timespec="seconds"), "provider": ps.get("provider"),
                  "model": ps.get("model") or "", "candidates": 0, "picks": [], "submitted": [], "error": ""}
        try:
            run, why = gate(ps, settings)
            if not run:
                result["error"] = why
                return result
            provider_id = str(ps.get("provider"))
            agent_name = ap.agent_name_of(provider_id)
            agent = ap.find_agent(self.store, agent_name) if agent_name else self._bridge_agent()
            if agent is None:
                result["error"] = f'agent "{agent_name}" not found' if agent_name else "no Grok Bot bridge agent"
                return result
            source = provider_id if agent_name else f"{ap.WAERHOUSE_PREFIX}{agent.get('name')}"
            model = str(ps.get("model") or "").strip() or str(agent.get("model") or "").strip()
            result["model"] = model
            cands = self._candidates(self.session())
            result["candidates"] = len(cands)
            if not cands:
                result["error"] = "no candidates"
                return result
            recent = ap.picks_with_outcomes(settings, limit=10).get("picks", [])
            held = {r["mint"] for r in recent if r.get("decision") in ("pending",) or r.get("outcome") == "position opened"}
            messages = build_messages(cands, recent, x_chatter(cands))
            reply = (self._ask or self.ask_model)(agent, model, messages)
            picks = [p for p in parse_picks(reply, cands) if p["mint"] not in held]
            result["picks"] = picks
            for p in picks[:MAX_PICKS_PER_CYCLE]:
                sub = self._submit(settings, mint=p["mint"], symbol=p["symbol"], thesis=p["thesis"],
                                   confidence=p["confidence"], source=source, model=model)
                result["submitted"].append(dict(p, **sub))
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        finally:
            self._log(result)
        return result

    def _bridge_agent(self) -> dict | None:
        try:
            for row in self.store.list_agents():
                kind, _ = ap.provider_kind(self.store, row)
                if kind == "bridge":
                    return row
        except Exception:
            pass
        return None

    def ask_model(self, agent: dict, model: str, messages: list[dict]) -> str:
        kind, provider = ap.build_agent_provider(self.store, agent)
        if kind == "bridge" and hasattr(provider, "bind_run"):
            provider.bind_run(agent_name=str(agent.get("name") or ""), agent_id=str(agent.get("id") or ""),
                              room_name="AI picker", origin="ai_picker",
                              bridge_bot=str(agent.get("bridge_bot") or ""))
        turn = provider.chat(messages, tools=None, temperature=0.2, max_tokens=800, model=model or "")
        return str(getattr(turn, "text", "") or "")

    def _log(self, result: dict) -> None:
        try:
            folder = Path(self.log_dir) if self.log_dir else Path(self.store.home)
            with open(folder / LOG_FILE, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(result, ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass

    # thread
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        def loop():
            while not self._stop.wait(TICK_S):
                try:
                    self.tick()
                except Exception:
                    pass

        self._thread = threading.Thread(target=loop, name="waerhouse-ai-picker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


_agent: PickerAgent | None = None
_agent_lock = threading.Lock()


def start(store) -> PickerAgent:
    global _agent
    with _agent_lock:
        if _agent is None:
            _agent = PickerAgent(store)
            _agent.start()
        return _agent


def current() -> PickerAgent | None:
    return _agent
