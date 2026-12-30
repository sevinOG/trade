// Read-only Trading screen for the phone. Polls the feed endpoints while it is open.
// It has no buttons that trade, start, stop or change anything.

import { el } from "/js/dom.js";
import { menuSelect } from "/js/manage.js";
import { createModelSelect } from "/js/model_select.js";

const POLL_MS = 5000;
const MAX_ROWS = 300;

const KNOWN = [
  ["sniper", "Sniper"],
  ["watchdog", "Exit watchdog"],
  ["stock_pilot", "Live stock pilot"],
  ["paper_stock", "Paper stock desk"],
  ["paper_crypto", "Paper crypto desk"],
];

const STATE_WORD = { ok: "OK", warn: "Warning", down: "Down", off: "Off" };

function eastern(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).replace("T", " ").replace("Z", "");
  try {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    }).formatToParts(d);
    const get = (t) => (parts.find((x) => x.type === t) || {}).value || "";
    return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")}:${get("second")} ET`;
  } catch {
    return d.toISOString().replace("T", " ").replace("Z", " UTC");
  }
}

function plainMoney(value, currency) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const cur = String(currency || "USD").toUpperCase();
  const text = Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return cur === "USD" ? `$${text}` : `${text} ${cur}`;
}

function age(seconds) {
  if (seconds === null || seconds === undefined) return "never";
  const s = Math.max(0, Number(seconds) || 0);
  if (s < 90) return `${Math.floor(s)} s ago`;
  if (s < 5400) return `${Math.floor(s / 60)} min ago`;
  if (s < 172800) return `${(s / 3600).toFixed(1)} h ago`;
  return `${(s / 86400).toFixed(1)} d ago`;
}

function money(value, currency) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
  const n = Number(value);
  const sign = n > 0 ? "+" : "";
  const cur = String(currency || "USD").toUpperCase();
  const text = Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return cur === "USD" ? `${n < 0 ? "-" : sign}$${text}` : `${sign}${n < 0 ? "-" : ""}${text} ${cur}`;
}

function light(title) {
  const dot = el("span", { class: "tr-dot off" });
  const state = el("div", { class: "tr-state" });
  const titleNode = el("div", { class: "tr-title", text: title });
  const detail = el("div", { class: "tr-detail" });
  const node = el("div", { class: "tr-light" }, [titleNode, el("div", { class: "tr-line" }, [dot, state]), detail]);
  return {
    node,
    set(comp, missing) {
      if (!comp) {
        dot.className = "tr-dot off";
        state.textContent = missing || "not reported";
        detail.textContent = "";
        return;
      }
      const st = comp.state || "off";
      dot.className = `tr-dot ${st}`;
      let word = STATE_WORD[st] || st;
      if (comp.stale && st === "down") word = "Down (stale)";
      state.textContent = comp.mode ? `${word} · ${comp.mode}` : word;
      if (comp.label) titleNode.textContent = comp.label;
      const bits = [];
      if (comp.heartbeat_at) bits.push(`heartbeat ${age(comp.heartbeat_age_s)}`);
      if (comp.detail) bits.push(comp.detail);
      detail.textContent = bits.join(" · ");
    },
    plain(st, text, det) {
      dot.className = `tr-dot ${st}`;
      state.textContent = text;
      detail.textContent = det || "";
    },
  };
}

function _makeTradeApi(ctx) {
  const req = (ctx && typeof ctx.request === "function")
    ? ctx.request
    : (ctx && ctx.api && typeof ctx.api.request === "function")
      ? (m, p, b) => ctx.api.request(m, p, b)
      : null;
  if (!req && ctx && ctx.api && typeof ctx.api.tradingStatus === "function") return ctx.api;
  return {
    tradingStatus: () => req("GET", "/api/v1/trading/status"),
    tradingEvents: ({ since, generation, limit = 200 } = {}) => {
      const q = new URLSearchParams();
      q.set("limit", String(limit));
      if (since !== undefined && since !== null) q.set("since", String(since));
      if (generation !== undefined && generation !== null) q.set("generation", String(generation));
      return req("GET", `/api/v1/trading/events?${q}`);
    },
    aiPicker: () => req("GET", "/api/v1/trading/ai-picker"),
    aiPickerModels: (provider) => req("GET", `/api/v1/trading/ai-picker/models?provider=${encodeURIComponent(provider || "grokbot")}`),
    aiPickerSave: (body) => req("POST", "/api/v1/trading/ai-picker", body),
  };
}

export function mount(parent, ctx) {
  return mountTrading(parent, { api: _makeTradeApi(ctx) });
}

export function mountTrading(parent, { api }) {
  const screen = el("section", { class: "screen trading" });
  const summary = el("div", { class: "tr-summary" });
  const note = el("p", { class: "note", text: "Read-only. No wallet keys or trade controls on the phone." });
  const grid = el("div", { class: "tr-grid" });
  const lights = {};
  for (const [name, title] of KNOWN) {
    lights[name] = light(title);
    grid.append(lights[name].node);
  }
  const feedLight = light("Feed updated");
  const pnl = el("div", { class: "tr-pnl" });
  const logTitle = el("h3", { class: "tr-log-title", text: "Event log" });
  const log = el("div", { class: "tr-log" });
  const picker = buildAiPicker(api);
  screen.append(el("h2", { class: "screen-title", text: "Trading" }), summary, note, grid, el("div", { class: "tr-grid two" }, [feedLight.node]), pnl, picker.node, logTitle, log);
  parent.append(screen);

  let rows = [];
  let cursor = null;
  let generation = null;
  let stopped = false;
  let timer = 0;

  function paintStatus(status) {
    if (!status || status.enabled === false) {
      summary.textContent = "Trading status is off on the PC.";
      summary.className = "tr-summary off";
    } else {
      const words = { ok: "All good", warn: "Warning", down: "Something is down", stale: "Feed is stale", missing: "No status file", unreadable: "Status file unreadable" };
      summary.textContent = (words[status.state] || status.state || "") + (status.error ? ` · ${status.error}` : "");
      summary.className = `tr-summary ${status.state || ""}`;
    }
    const comps = {};
    for (const c of (status && status.components) || []) comps[c.name] = c;
    const off = !status || status.enabled === false;
    for (const [name] of KNOWN) lights[name].set(comps[name], off ? "off" : "not reported");
    if (off) {
      feedLight.plain("off", "Off", "");
    } else {
      const fresh = status.updated_at && !status.file_stale;
      feedLight.plain(fresh ? "ok" : status.updated_at ? "down" : "off", age(status.updated_age_s), (status.updated_at ? eastern(status.updated_at) : "") + (status.schema_note ? ` · ${status.schema_note}` : ""));
    }
    pnl.replaceChildren();
    const p = status && status.pnl;
    pnl.append(el("div", { class: "tr-title", text: "P&L" }));
    if (!p) {
      pnl.append(el("div", { class: "tr-detail", text: "No P&L reported." }));
    } else {
      pnl.append(el("div", { text: `Live money · realized today: ${money(p.realized_today, p.currency)}   Unrealized: ${money(p.unrealized, p.currency)}` }));
      for (const [name, item] of Object.entries(p.by_component || {})) {
        const known = KNOWN.find(([id]) => id === name);
        const label = known ? known[1] : name.replace(/_/g, " ");
        const bits = [`realized today ${money(item.realized_today, p.currency)}`, `unrealized ${money(item.unrealized, p.currency)}`];
        if (item.total !== null && item.total !== undefined) bits.push(`total ${money(item.total, p.currency)}`);
        if (item.equity_usd !== null && item.equity_usd !== undefined) bits.push(`equity ${plainMoney(item.equity_usd, p.currency)}`);
        if (item.open_positions !== null && item.open_positions !== undefined) bits.push(`open ${item.open_positions}`);
        const tag = item.live === true ? " (live)" : item.live === false ? " (paper)" : "";
        pnl.append(el("div", { class: "tr-detail", text: `${label}${tag}: ${bits.join(", ")}` }));
      }
    }
  }

  function paintLog(resp) {
    if (resp && resp.enabled === false) {
      rows = [];
      log.replaceChildren(el("div", { class: "tr-detail", text: "Trading status is off." }));
      return;
    }
    if (resp.reset || generation === null || resp.generation !== generation) rows = [];
    generation = resp.generation;
    const seen = new Set(rows.map((r) => r.id));
    for (const e of resp.events || []) if (!seen.has(e.id)) rows.push(e);
    if (rows.length > MAX_ROWS) rows = rows.slice(-MAX_ROWS);
    cursor = resp.cursor;
    const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
    log.replaceChildren();
    if (!rows.length) {
      log.append(el("div", { class: "tr-detail", text: resp.error || "No events yet." }));
      return;
    }
    for (const e of rows) {
      const ts = e.ts ? eastern(e.ts) : "";
      log.append(
        el("div", { class: `tr-event ${e.level || "info"}` }, [
          el("span", { class: "tr-ts", text: ts }),
          el("span", { class: "tr-level", text: String(e.level || "").toUpperCase() }),
          el("span", { class: "tr-comp", text: e.component || "" }),
          el("span", { class: "tr-msg", text: e.msg || "" }),
        ]),
      );
    }
    if (atEnd) log.scrollTop = log.scrollHeight;
  }

  async function refresh() {
    if (stopped) return;
    try {
      const status = await api.tradingStatus();
      paintStatus(status);
      const query = cursor === null ? { limit: 200 } : { since: cursor, generation, limit: 200 };
      const resp = await api.tradingEvents(query);
      paintLog(resp || { events: [] });
      await picker.refresh();

    } catch (error) {
      summary.textContent = error && error.message ? error.message : "Could not load trading status";
      summary.className = "tr-summary down";
    }
    if (!stopped) timer = setTimeout(refresh, POLL_MS);
  }

  refresh();
  return {
    destroy() {
      stopped = true;
      picker.destroy();
      clearTimeout(timer);
    },
  };
}

// --- AI picker -----------------------------------------------------------------------------
// Toggle + provider/model dropdowns. Saving writes only memecoin_pilot/ai_picker_settings.json on
// the PC. Recent picks and outcomes are read-only. No buy/sell buttons.
function shortMint(mint) {
  const m = String(mint || "");
  return m.length > 10 ? `${m.slice(0, 4)}…${m.slice(-4)}` : m;
}

function shortTs(value) {
  return String(value || "").replace("T", " ").slice(0, 19);
}

function buildAiPicker(api) {
  const node = el("div", { class: "tr-picker" });
  node.append(el("div", { class: "tr-title", text: "AI picker (memecoin pilot)" }));
  const enabled = el("input", { type: "checkbox", id: "aiPickerEnabled" });
  const toggleLabel = el("label", { class: "tr-picker-toggle", for: "aiPickerEnabled" }, [enabled, el("span", { text: " AI picker on" })]);
  const provider = menuSelect("aiPickerProvider");
  provider.classList.add("tr-picker-select");
  const model = createModelSelect({ id: "aiPickerModel", emptyLabel: "(agent default)", emptyListNote: "" });
  model.node.classList.add("tr-picker-select");
  const save = el("button", { class: "tr-picker-save", type: "button", text: "Save" });
  const state = el("div", { class: "tr-detail tr-picker-state" });
  const picksBox = el("div", { class: "tr-picker-picks" });
  node.append(
    toggleLabel,
    el("div", { class: "tr-picker-row" }, [el("span", { class: "tr-detail", id: "aiPickerProvider-label", text: "Provider" }), provider]),
    el("div", { class: "tr-picker-row" }, [el("span", { class: "tr-detail", id: "aiPickerModel-label", text: "Model" }), model.node]),
    model.note,
    save,
    state,
    el("div", { class: "tr-title tr-picker-subtitle", text: "Recent AI picks" }),
    picksBox,
  );
  let dirty = false;
  let loaded = false;
  let modelsLoadedFor = null;

  const markDirty = () => {
    dirty = true;
  };
  enabled.addEventListener("change", markDirty);

  function fillModels(providerId, selected) {
    modelsLoadedFor = `${providerId || ""}|${selected || ""}`;
    return model.load(() => api.aiPickerModels(providerId), selected || "", {
      fallbackNote: "Could not load models; keeping saved model.",
    });
  }

  provider.addEventListener("change", () => {
    dirty = true;
    fillModels(provider.value, "");
  });
  model.node.addEventListener("change", markDirty);

  function paintState(data) {
    const s = (data && data.settings) || {};
    const picker = (data && data.picker) || {};
    if (s.status === "no_folder") {
      state.textContent = s.error || "";
      return;
    }
    const bits = [`Picker ${s.enabled ? "on" : "off"}`, `provider ${s.provider || ""}`, `model ${s.model || "(default)"}`];
    if (s.updated_ts) bits.push(`saved ${shortTs(s.updated_ts)} ET`);
    if (s.status === "missing") bits.push("no settings file yet (pilot default: on, grokbot)");
    if (s.error) bits.push(s.error);
    if (s.enabled) {
      if (picker.runs_here) {
        let t = `Waerhouse picker runs every ${picker.interval_min || 15} min`;
        const last = picker.last_result || {};
        if (last.ts) t += ` · last cycle ${shortTs(last.ts)}: ${(last.submitted || []).filter((x) => x.ok).length} pick(s) submitted`;
        if (last.error) t += ` · ${last.error}`;
        bits.push(t);
      } else if (picker.reason) bits.push(picker.reason);
    }
    state.textContent = bits.join(" · ");
    state.className = `tr-detail tr-picker-state ${s.enabled ? "on" : "off"}`;
  }

  function paintPicks(data) {
    const picks = ((data && data.picks) || {}).picks || [];
    picksBox.replaceChildren();
    if (!picks.length) {
      const files = ((data && data.picks) || {}).files || {};
      const missing = Object.keys(files).filter((k) => !files[k]);
      picksBox.append(el("div", { class: "tr-detail", text: "No AI picks yet." + (missing.length ? ` Missing: ${missing.join(", ")}.` : "") }));
      return;
    }
    for (const r of picks) {
      let src = r.source || "";
      if (r.model) src += ` / ${r.model}`;
      const outcome = r.outcome && r.outcome !== r.decision ? `${r.decision} · ${r.outcome}` : (r.outcome || r.decision || "");
      const reason = r.reason && r.reason !== outcome && r.reason !== r.decision ? r.reason : "";
      picksBox.append(
        el("div", { class: `tr-pick ${r.decision || ""}` }, [
          el("div", { class: "tr-pick-head" }, [
            el("span", { class: "tr-pick-sym", text: r.symbol || "?" }),
            el("span", { class: "tr-ts", text: shortTs(r.ts_et) }),
            el("span", { class: `tr-pick-dec ${r.decision || ""}`, text: r.decision || "" }),
          ]),
          el("div", { class: "tr-detail", text: `${shortMint(r.mint)} · ${src}${r.confidence !== null && r.confidence !== undefined ? ` · conf ${Number(r.confidence).toFixed(2)}` : ""}` }),
          r.thesis ? el("div", { class: "tr-pick-thesis", text: r.thesis }) : null,
          el("div", { class: "tr-detail", text: `Outcome: ${outcome}${reason ? ` — ${reason}` : ""}` }),
        ]),
      );
    }
  }

  function paintForm(data) {
    const s = (data && data.settings) || {};
    enabled.checked = !!s.enabled;
    provider.replaceChildren();
    const list = (data && data.providers) || [];
    const current = s.provider || "grokbot";
    for (const p of list) provider.append(el("option", { value: p.id, text: p.label || p.id }));
    if (!list.some((p) => p.id === current)) provider.append(el("option", { value: current, text: current }));
    provider.value = current;
    const key = `${current}|${s.model || ""}`;
    if (modelsLoadedFor !== key) fillModels(current, s.model || "");
  }

  async function refresh() {
    try {
      const data = await api.aiPicker();
      if (!dirty) paintForm(data);
      loaded = true;
      paintState(data);
      paintPicks(data);
    } catch (error) {
      if (!loaded) state.textContent = error && error.message ? error.message : "Could not load the AI picker";
    }
  }

  save.addEventListener("click", async () => {
    save.disabled = true;
    try {
      const data = await api.aiPickerSave({ enabled: enabled.checked, provider: provider.value || "grokbot", model: model.value || "" });
      dirty = false;
      modelsLoadedFor = null;
      paintForm(data);
      paintState(data);
      paintPicks(data);
    } catch (error) {
      state.textContent = `Not saved: ${error && error.message ? error.message : "error"}`;
    } finally {
      save.disabled = false;
    }
  });

  return { node, refresh, destroy() { provider.closeMenu(); model.closeMenu(); } };
}
