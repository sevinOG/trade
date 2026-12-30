"""AI picker panel on the desktop Trading tab.

Toggle + provider/model dropdowns write only memecoin_pilot/ai_picker_settings.json (atomically).
Recent picks and outcomes are read-only. No buy/sell buttons, no keys, no wallet.
"""

from __future__ import annotations

import html
import json
import threading
import urllib.parse
import urllib.request

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from trade import service

DECISION_COLORS = {
    "bought": "#3ecf8e",
    "pending": "#f2b84b",
    "rejected": "#ef5b5b",
    "expired": "#6b7280",
    "ignored": "#6b7280",
}


def _short_mint(mint: str) -> str:
    mint = str(mint or "")
    return f"{mint[:4]}…{mint[-4:]}" if len(mint) > 10 else mint


def _ts(value: str) -> str:
    text = str(value or "")
    return text.replace("T", " ")[:19]


class AiPickerPanel(QFrame):
    def __init__(self, parent=None, *, base_url: str = ""):
        super().__init__(parent)
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.setObjectName("aiPickerPanel")
        self.setProperty("card", "true")
        self._loading = False
        self._dirty = False
        self._models_cache: dict[str, dict] = {}
        self._threads: list[threading.Thread] = []
        self._pending: list = []
        self._pending_lock = threading.Lock()
        self._poll = QTimer(self)
        self._poll.setInterval(150)
        self._poll.timeout.connect(self._drain_models)

        box = QVBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 8)
        box.setSpacing(6)
        title = QLabel("AI picker (memecoin pilot)")
        title.setStyleSheet("font-weight:600;")
        box.addWidget(title)

        row = QHBoxLayout()
        self.enabled_box = QCheckBox("AI picker on")
        self.enabled_box.setObjectName("aiPickerEnabled")
        self.provider = QComboBox()
        self.provider.setObjectName("aiPickerProvider")
        self.provider.setMinimumWidth(200)
        self.model = QComboBox()
        self.model.setObjectName("aiPickerModel")
        self.model.setEditable(True)
        self.model.setMinimumWidth(180)
        self.save_btn = QPushButton("Save")
        self.save_btn.setObjectName("aiPickerSave")
        self.save_btn.clicked.connect(self.save)
        row.addWidget(self.enabled_box)
        row.addSpacing(10)
        row.addWidget(QLabel("Provider"))
        row.addWidget(self.provider)
        row.addWidget(QLabel("Model"))
        row.addWidget(self.model, 1)
        row.addWidget(self.save_btn)
        box.addLayout(row)

        self.state = QLabel()
        self.state.setObjectName("aiPickerState")
        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.TextFormat.RichText)
        box.addWidget(self.state)

        self.enabled_box.toggled.connect(self._mark_dirty)
        self.provider.currentIndexChanged.connect(self._provider_changed)
        self.model.currentTextChanged.connect(self._mark_dirty)

        picks_title = QLabel("Recent AI picks")
        picks_title.setStyleSheet("font-weight:600;")
        box.addWidget(picks_title)
        self.table = QTableWidget(0, 7)
        self.table.setObjectName("aiPickerTable")
        self.table.setHorizontalHeaderLabels(["Time (ET)", "Symbol", "Mint", "Source / model", "Conf.", "Decision", "Outcome / reason"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(150)
        box.addWidget(self.table)
        self.picks_note = QLabel()
        self.picks_note.setStyleSheet("color:#9aa4b2;")
        box.addWidget(self.picks_note)
        self.refresh()

    # -- data ------------------------------------------------------------
    def _mark_dirty(self, *_a) -> None:
        if not self._loading:
            self._dirty = True

    def _http_json(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def refresh(self) -> None:
        try:
            payload = self._http_json("GET", "/api/v1/trading/ai-picker") if self.base_url else service.ai_picker_payload()
        except Exception as exc:
            if self.base_url:
                self.state.setText('<span style="color:#ef5b5b;">●</span> Trade server offline — AI picker unavailable.')
            else:
                self.state.setText(f"Could not read the AI picker settings ({type(exc).__name__}).")
            return
        self.render(payload)

    def render(self, payload: dict) -> None:
        s = payload.get("settings") or {}
        providers = payload.get("providers") or []
        if not self._dirty:
            self._loading = True
            self.enabled_box.setChecked(bool(s.get("enabled")))
            current = str(s.get("provider") or "grokbot")
            self.provider.clear()
            ids = []
            for p in providers:
                self.provider.addItem(str(p.get("label") or p.get("id")), str(p.get("id")))
                ids.append(str(p.get("id")))
            if current not in ids:
                self.provider.addItem(current, current)
            self.provider.setCurrentIndex(max(0, self.provider.findData(current)))
            self._fill_models(current, str(s.get("model") or ""))
            self._loading = False
        self._render_state(s, payload)
        self._render_picks(payload.get("picks") or {})

    def _render_state(self, s: dict, payload: dict) -> None:
        bits = []
        if s.get("status") == "no_folder":
            self.state.setText(html.escape(str(s.get("error") or "")))
            return
        on = bool(s.get("enabled"))
        bits.append(f'<span style="color:{"#3ecf8e" if on else "#6b7280"}">●</span> Picker {"on" if on else "off"}')
        bits.append(f"provider {html.escape(str(s.get('provider') or ''))}")
        bits.append(f"model {html.escape(str(s.get('model') or '(default)'))}")
        if s.get("updated_ts"):
            bits.append(f"saved {_ts(s['updated_ts'])} ET")
        if s.get("status") == "missing":
            bits.append("no settings file yet (pilot default: on, grokbot)")
        if s.get("error"):
            bits.append(html.escape(str(s["error"])))
        picker = payload.get("picker") or {}
        if on:
            if picker.get("runs_here"):
                text = f"Waerhouse picker runs every {picker.get('interval_min', 15):g} min"
                last = picker.get("last_result") or {}
                if last:
                    subs = [x for x in last.get("submitted") or [] if x.get("ok")]
                    text += f" · last cycle {_ts(last.get('ts'))}: {len(subs)} pick(s) submitted"
                    if last.get("error"):
                        text += f" · {html.escape(str(last['error']))}"
                bits.append(text)
            else:
                bits.append(html.escape(str(picker.get("reason") or "")))
        self.state.setText(" · ".join(b for b in bits if b))

    def _render_picks(self, picks: dict) -> None:
        rows = picks.get("picks") or []
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            src = str(r.get("source") or "")
            if r.get("model"):
                src += f" / {r['model']}"
            conf = r.get("confidence")
            outcome = str(r.get("outcome") or r.get("decision") or "")
            reason = str(r.get("reason") or "")
            if outcome != r.get("decision") and r.get("decision"):
                outcome = f"{r['decision']} · {outcome}"
            if reason and reason not in outcome:
                outcome = f"{outcome} — {reason}"
            vals = [
                _ts(r.get("ts_et")),
                str(r.get("symbol") or ""),
                _short_mint(r.get("mint")),
                src,
                "" if conf is None else f"{conf:.2f}",
                str(r.get("decision") or ""),
                outcome,
            ]
            for j, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if j == 2:
                    item.setToolTip(str(r.get("mint") or ""))
                if j == 5:
                    from PySide6.QtGui import QColor

                    color = DECISION_COLORS.get(str(r.get("decision")), "")
                    if color:
                        item.setForeground(QColor(color))
                self.table.setItem(i, j, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        files = picks.get("files") or {}
        if picks.get("error"):
            self.picks_note.setText(str(picks["error"]))
        elif not rows:
            missing = [k for k, v in files.items() if not v]
            self.picks_note.setText("No AI picks yet." + (f" Missing: {', '.join(missing)}." if missing else ""))
        else:
            self.picks_note.setText("Read-only. Picks expire after 20 min if the sniper has not evaluated them.")

    def _drain_models(self) -> None:
        with self._pending_lock:
            items, self._pending = self._pending, []
        for provider, data in items:
            self._on_models(provider, data)
        if not any(t.is_alive() for t in self._threads) and not items:
            self._poll.stop()

    # -- models ----------------------------------------------------------
    def _fill_models(self, provider: str, selected: str) -> None:
        cached = self._models_cache.get(provider)
        self.model.blockSignals(True)
        self.model.clear()
        self.model.addItem("(agent default)", "")
        models = list((cached or {}).get("models") or [])
        for m in models:
            self.model.addItem(m, m)
        if selected and selected not in models:
            self.model.addItem(selected, selected)
        idx = self.model.findData(selected) if selected else 0
        self.model.setCurrentIndex(max(0, idx))
        self.model.blockSignals(False)
        if cached is None:
            def work():
                try:
                    if self.base_url:
                        q = urllib.parse.urlencode({"provider": provider})
                        data = self._http_json("GET", f"/api/v1/trading/ai-picker/models?{q}")
                    else:
                        data = service.ai_picker_models(provider)
                except Exception as exc:
                    data = {"models": [], "note": type(exc).__name__}
                # Hand the result to the GUI thread through a queue (no cross-thread Qt calls).
                with self._pending_lock:
                    self._pending.append((provider, data))

            thread = threading.Thread(target=work, name="ai-picker-models", daemon=True)
            self._threads = [t for t in self._threads if t.is_alive()]
            self._threads.append(thread)
            thread.start()
            self._poll.start()

    def _on_models(self, provider: str, data: object) -> None:
        self._models_cache[provider] = dict(data or {})
        if str(self.provider.currentData() or "") != provider:
            return
        selected = self.model.currentData()
        if selected is None:
            selected = self.model.currentText().strip()
        was_loading = self._loading
        self._loading = True
        self._fill_models(provider, str(selected or ""))
        self._loading = was_loading

    def _provider_changed(self, *_a) -> None:
        if self._loading:
            return
        self._dirty = True
        self._fill_models(str(self.provider.currentData() or "grokbot"), "")

    # -- save ------------------------------------------------------------
    def save(self) -> None:
        model = self.model.currentData()
        if model is None or (self.model.currentText().strip() not in ("", "(agent default)")
                             and self.model.currentText().strip() != str(model)):
            model = self.model.currentText().strip()
        if str(model) == "(agent default)":
            model = ""
        body = {
            "enabled": self.enabled_box.isChecked(),
            "provider": str(self.provider.currentData() or "grokbot"),
            "model": str(model or ""),
        }
        try:
            if self.base_url:
                payload = self._http_json("POST", "/api/v1/trading/ai-picker", body)
            else:
                payload = service.ai_picker_save(body)
        except Exception as exc:
            self.state.setText(f"Not saved: {html.escape(str(exc))}")
            return
        self._dirty = False
        self.render(payload)

    def shutdown(self, timeout: float = 2.0) -> None:
        """Stop the model-list poll timer and wait for any background model threads to finish."""
        try:
            self._poll.stop()
        except Exception:
            pass
        for thread in list(self._threads):
            if thread.is_alive():
                thread.join(timeout=timeout)
        self._threads = [t for t in self._threads if t.is_alive()]

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)
