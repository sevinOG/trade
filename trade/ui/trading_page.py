"""Trading tab: read-only status lights, P&L, research shadows, and the trading event log.

This page only reads the status.json, events.jsonl, and optional research_shadows.json files the
external trading feed exporter writes. It has no trade buttons, never touches keys, and never
starts or stops any bot. The setup form only stores the feed paths in Waerhouse settings.
"""

from __future__ import annotations

import html
import json
import urllib.parse
import urllib.request

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,

    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from trade import feed, service

COLORS = {
    "ok": "#3ecf8e",
    "warn": "#f2b84b",
    "down": "#ef5b5b",
    "stale": "#ef5b5b",
    "off": "#6b7280",
    "missing": "#6b7280",
    "unreadable": "#ef5b5b",
}
LEVEL_COLORS = {"info": "", "warn": "#c98a12", "error": "#d23f3f", "trade": "#2f7fd6"}
REFRESH_MS = 3000
EVENT_LINES = 200


def _usd(value) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ""
    return f"{sign}${value:,.2f}"


def _money(value, currency: str) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ""
    symbol = "$" if currency.upper() == "USD" else ""
    return f"{sign}{symbol}{value:,.2f}" + ("" if symbol else f" {currency}")


def _plain_money(value, currency: str) -> str:
    if value is None:
        return "—"
    symbol = "$" if str(currency).upper() == "USD" else ""
    return f"{symbol}{value:,.2f}" + ("" if symbol else f" {currency}")


def _dot(state: str) -> str:
    color = COLORS.get(state, "#6b7280")
    return f'<span style="color:{color}; font-size:18px;">●</span>'


class _Light(QFrame):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setProperty("card", "true")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 8, 10, 8)
        box.setSpacing(2)
        self.title = QLabel(title)
        self.title.setStyleSheet("font-weight:600;")
        self.state = QLabel()
        self.state.setTextFormat(Qt.TextFormat.RichText)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setStyleSheet("color:#9aa4b2;")
        box.addWidget(self.title)
        box.addWidget(self.state)
        box.addWidget(self.detail)

    def show_component(self, comp: dict | None, missing_text: str = "not reported") -> None:
        if comp is None:
            self.state.setText(f"{_dot('off')} {html.escape(missing_text)}")
            self.detail.setText("")
            return
        state = comp.get("state", "off")
        label = comp.get("label") or ""
        word = {"ok": "OK", "warn": "Warning", "down": "Down", "off": "Off"}.get(state, state)
        if comp.get("stale") and state == "down":
            word = "Down (stale)"
        text = f"{_dot(state)} {html.escape(word)}"
        if comp.get("mode"):
            text += f" · {html.escape(str(comp['mode']))}"
        self.state.setText(text)
        if label:
            self.title.setText(str(label))
        bits = []
        if comp.get("heartbeat_at"):
            bits.append(f"heartbeat {feed.format_age(comp.get('heartbeat_age_s'))}")
        if comp.get("detail"):
            bits.append(str(comp["detail"]))
        self.detail.setText(" · ".join(bits))


class TradingPage(QWidget):
    def __init__(self, window=None, parent=None, *, base_url: str = ""):
        super().__init__(parent)
        self.setObjectName("tradingPage")
        self.window_ref = window
        self.base_url = str(base_url or "").strip().rstrip("/")
        self._offline = False
        self._settings: dict = {}
        self._last_events_key = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        scroll.setWidget(body)
        outer.addWidget(scroll)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("Trading")
        title.setStyleSheet("font-size:18px; font-weight:600;")
        self.summary = QLabel()
        self.summary.setObjectName("tradingSummary")
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        self.setup_btn = QPushButton("Setup")
        self.setup_btn.setCheckable(True)
        self.setup_btn.toggled.connect(self._toggle_setup)
        head.addWidget(title)
        head.addSpacing(12)
        head.addWidget(self.summary, 1)
        head.addWidget(self.setup_btn)
        layout.addLayout(head)

        note = QLabel("Read-only. Waerhouse shows the trading service's status and log. It holds no wallet keys and cannot place trades.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#9aa4b2;")
        layout.addWidget(note)

        self.setup = self._build_setup()
        self.setup.setVisible(False)
        layout.addWidget(self.setup)

        grid = QGridLayout()
        grid.setSpacing(8)
        self.lights: dict[str, _Light] = {}
        for i, (name, label) in enumerate(feed.KNOWN_COMPONENTS):
            light = _Light(label)
            light.setObjectName(f"tradingLight_{name}")
            self.lights[name] = light
            grid.addWidget(light, 0, i)
        self.feed_light = _Light("Feed updated")
        self.feed_light.setObjectName("tradingLight_feed")
        grid.addWidget(self.feed_light, 1, 0, 1, 5)
        self.extra_row = QHBoxLayout()
        layout.addLayout(grid)
        self.extra_lights: dict[str, _Light] = {}
        self.extra_host = QWidget()
        self.extra_host.setLayout(self.extra_row)
        self.extra_host.setVisible(False)
        layout.addWidget(self.extra_host)

        pnl_card = QFrame()
        pnl_card.setProperty("card", "true")
        pnl_box = QVBoxLayout(pnl_card)
        pnl_box.setContentsMargins(10, 8, 10, 8)
        pnl_title = QLabel("P&L")
        pnl_title.setStyleSheet("font-weight:600;")
        self.pnl = QLabel("No P&L reported.")
        self.pnl.setObjectName("tradingPnl")
        self.pnl.setTextFormat(Qt.TextFormat.RichText)
        self.pnl.setWordWrap(True)
        pnl_box.addWidget(pnl_title)
        pnl_box.addWidget(self.pnl)
        layout.addWidget(pnl_card)

        shadows_card = QFrame()
        shadows_card.setProperty("card", "true")
        shadows_box = QVBoxLayout(shadows_card)
        shadows_box.setContentsMargins(10, 8, 10, 8)
        shadows_title = QLabel("Research shadows")
        shadows_title.setStyleSheet("font-weight:600;")
        self.shadows_updated = QLabel("no data")
        self.shadows_updated.setObjectName("tradingShadowsUpdated")
        self.shadows_stale = QLabel("")
        self.shadows_stale.setObjectName("tradingShadowsStale")
        self.shadows_stale.setStyleSheet("color:#f2b84b;")
        self.shadows_stale.setWordWrap(True)
        self.shadows = QLabel("no data")
        self.shadows.setObjectName("tradingShadows")
        self.shadows.setWordWrap(True)
        self.shadows.setTextFormat(Qt.TextFormat.PlainText)
        from PySide6.QtCharts import QChart, QChartView
        from PySide6.QtGui import QPainter

        self._reject_chart = QChart()
        self._reject_chart.setTitle("Sniper rejections by filter")
        self._reject_chart.legend().setVisible(True)
        self.rejection_chart = QChartView(self._reject_chart)
        self.rejection_chart.setObjectName("tradingRejectionChart")
        self.rejection_chart.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.rejection_chart.setMinimumHeight(220)
        kalshi_title = QLabel("Kalshi weather paper shadow")
        kalshi_title.setStyleSheet("font-weight:600;")
        self.kalshi = QLabel("no data")
        self.kalshi.setObjectName("tradingKalshi")
        self.kalshi.setWordWrap(True)
        self.kalshi.setTextFormat(Qt.TextFormat.PlainText)
        small_title = QLabel("Small-cap shadows vs SPY")
        small_title.setStyleSheet("font-weight:600;")
        self.smallcap = QLabel("no data")
        self.smallcap.setObjectName("tradingSmallcap")
        self.smallcap.setWordWrap(True)
        self.smallcap.setTextFormat(Qt.TextFormat.PlainText)
        shadows_box.addWidget(shadows_title)
        shadows_box.addWidget(self.shadows_updated)
        shadows_box.addWidget(self.shadows_stale)
        shadows_box.addWidget(self.shadows)
        shadows_box.addWidget(self.rejection_chart)
        shadows_box.addWidget(kalshi_title)
        shadows_box.addWidget(self.kalshi)
        shadows_box.addWidget(small_title)
        shadows_box.addWidget(self.smallcap)
        layout.addWidget(shadows_card)

        from trade.ui.ai_picker_panel import AiPickerPanel

        self.ai_picker = AiPickerPanel(self, base_url=self.base_url)
        layout.addWidget(self.ai_picker)

        log_title = QLabel("Event log")
        log_title.setStyleSheet("font-weight:600;")
        layout.addWidget(log_title)
        from PySide6.QtWidgets import QTextEdit

        self.log = QTextEdit()
        self.log.setObjectName("tradingLog")
        self.log.setReadOnly(True)
        self.log.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.log.setMinimumHeight(260)
        self.log.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace;")
        layout.addWidget(self.log, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    # -- setup -----------------------------------------------------------
    def _build_setup(self) -> QWidget:
        card = QFrame()
        card.setProperty("card", "true")
        form = QFormLayout(card)
        form.setContentsMargins(12, 12, 12, 12)
        self.enabled_box = QCheckBox("Show trading status (read the feed files)")
        self.feed_dir = QLineEdit()
        self.feed_dir.setPlaceholderText(r"Folder with status.json and events.jsonl (default on Windows: %USERPROFILE%\trading_feed)")
        self.status_path = QLineEdit()
        self.status_path.setPlaceholderText("Optional: status.json somewhere else")
        self.events_path = QLineEdit()
        self.events_path.setPlaceholderText("Optional: events.jsonl somewhere else")
        self.bots_dir = QLineEdit()
        self.bots_dir.setObjectName("tradingBotsDir")
        self.bots_dir.setPlaceholderText(r"trading_bots folder for the AI picker (default on Windows: %USERPROFILE%\trading_bots)")
        self.shadows_path = QLineEdit()
        self.shadows_path.setObjectName("tradingShadowsPath")
        self.shadows_path.setPlaceholderText(
            r"Optional: research_shadows.json (default: <trading_bots>\_dashboard\research_shadows.json)"
        )
        form.addRow(self.enabled_box)
        form.addRow("Feed folder", self._with_browse(self.feed_dir, folder=True))
        form.addRow("Status file", self._with_browse(self.status_path))
        form.addRow("Events file", self._with_browse(self.events_path))
        form.addRow("Trading bots folder", self._with_browse(self.bots_dir, folder=True))
        form.addRow("Research shadows file", self._with_browse(self.shadows_path))
        row = QHBoxLayout()
        save = QPushButton("Save")
        save.clicked.connect(self._save_setup)
        self.setup_note = QLabel("")
        row.addWidget(save)
        row.addWidget(self.setup_note, 1)
        form.addRow(row)
        return card

    def _with_browse(self, field: QLineEdit, folder: bool = False) -> QWidget:
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        btn = QPushButton("Browse…")

        def pick():
            if folder:
                path = QFileDialog.getExistingDirectory(self, "Choose folder", field.text().strip())
            else:
                path, _ = QFileDialog.getOpenFileName(self, "Choose file", field.text().strip())
            if path:
                field.setText(path)

        btn.clicked.connect(pick)
        row.addWidget(field, 1)
        row.addWidget(btn)
        return host

    def _toggle_setup(self, on: bool) -> None:
        if on:
            self._load_setup()
        self.setup.setVisible(on)

    def _client(self):
        return getattr(self.window_ref, "client", None)

    def _load_setup(self) -> None:
        s = self._read_settings()
        self.enabled_box.setChecked(bool(s.get("trading_enabled")))
        self.feed_dir.setText(str(s.get("trading_feed_dir") or ""))
        self.status_path.setText(str(s.get("trading_status_path") or ""))
        self.events_path.setText(str(s.get("trading_events_path") or ""))
        self.bots_dir.setText(str(s.get("trading_bots_dir") or ""))
        self.shadows_path.setText(str(s.get("trading_research_shadows_path") or ""))
        self.setup_note.setText("")

    def _http_json(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=3.5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _save_setup(self) -> None:
        fields = {
            "trading_feed_dir": self.feed_dir.text().strip(),
            "trading_status_path": self.status_path.text().strip(),
            "trading_events_path": self.events_path.text().strip(),
            "trading_bots_dir": self.bots_dir.text().strip(),
            "trading_research_shadows_path": self.shadows_path.text().strip(),
        }
        try:
            if self.base_url:
                self._http_json("POST", "/api/v1/trading/config", fields)
            else:
                from trade.config import TradeStore as Store

                Store().save_settings(fields)
            self.setup_note.setText("Saved.")
        except Exception as exc:
            self.setup_note.setText(f"Could not save ({type(exc).__name__}).")
        self._last_events_key = None
        self.refresh()

    def _read_settings(self) -> dict:
        try:
            if self.base_url:
                return self._http_json("GET", "/api/v1/trading/config")
            from trade.config import TradeStore as Store

            return Store().settings()
        except Exception:
            return {}

    # -- refresh ---------------------------------------------------------
    def refresh(self) -> None:
        if self.base_url:
            try:
                status = self._http_json("GET", "/api/v1/trading/status")
                events = self._http_json("GET", f"/api/v1/trading/events?limit={EVENT_LINES}")
            except Exception as exc:
                self._offline = True
                self.summary.setText(
                    f'<span style="color:#ef5b5b;">●</span> Trade server offline ({self.base_url}) — '
                    f'start the standalone Trade app and click Refresh. ({type(exc).__name__})'
                )
                self._show_shadows({"state": "no data"})
                return
            self._offline = False
            self.render(status, events)
            self._show_shadows(status.get("research_shadows") or {"state": "no data"})
            return
        settings = self._read_settings()
        self._settings = settings
        try:
            status = service.status_payload(settings=settings)
            events = service.events_payload(settings=settings, limit=EVENT_LINES)
        except Exception as exc:
            self.summary.setText(f"Could not read the trading feed ({type(exc).__name__}).")
            self._render_shadows(settings)
            return
        self.render(status, events)
        self._render_shadows(settings)

    def _render_shadows(self, settings: dict) -> None:
        try:
            from trade import shadows

            payload = service.shadows_payload(settings=settings)
            self._show_shadows(payload)
        except Exception:
            self._show_shadows({"state": "no data"})

    def _show_shadows(self, payload: dict) -> None:
        from trade import shadows

        if not payload or payload.get("state") != "ok":
            self.shadows_updated.setText("no data")
            self.shadows_stale.setText("")
            self.shadows.setText("no data")
            self.kalshi.setText("no data")
            self.smallcap.setText("no data")
            self._fill_rejection_chart([])
            return
        updated = payload.get("updated_ts") or "no data"
        self.shadows_updated.setText(f"updated_ts {updated}")
        self.shadows_stale.setText(str(payload.get("stale_hint") or ""))
        sniper = payload.get("sniper_research") or {}
        if not sniper.get("present"):
            self.shadows.setText("Sniper research: no data")
            self._fill_rejection_chart([])
        else:
            bits = [
                f"candidates today {sniper.get('candidates_today') if sniper.get('candidates_today') is not None else '—'}",
                f"7d {sniper.get('candidates_7d') if sniper.get('candidates_7d') is not None else '—'}",
                f"HQ pass today {sniper.get('hq_pass_today') if sniper.get('hq_pass_today') is not None else '—'}",
                f"7d {sniper.get('hq_pass_7d') if sniper.get('hq_pass_7d') is not None else '—'}",
            ]
            last = sniper.get("last_20_rejections") or []
            if last:
                bits.append(f"last rejections {len(last)}")
            self.shadows.setText("Sniper research: " + " · ".join(bits))
            self._fill_rejection_chart(shadows.rejection_chart_rows(sniper))
        kalshi = payload.get("kalshi_weather_shadow") or {}
        if not kalshi.get("present"):
            self.kalshi.setText("no data")
        else:
            wins = kalshi.get("wins")
            settled = kalshi.get("settled_trades")
            self.kalshi.setText(
                "\n".join(
                    [
                        f"Today P&L {_usd(kalshi.get('today_pnl_usd'))} vs baseline {_usd(kalshi.get('today_baseline_pnl_usd'))}",
                        f"Cumulative P&L {_usd(kalshi.get('cumulative_pnl_usd'))} vs baseline {_usd(kalshi.get('cumulative_baseline_pnl_usd'))}",
                        f"Wins/settled {wins if wins is not None else '—'} / {settled if settled is not None else '—'}",
                        f"Open positions {kalshi.get('open_positions_count') if kalshi.get('open_positions_count') is not None else '—'}",
                        f"Last scan {kalshi.get('last_scan_ts') or '—'} · last settle {kalshi.get('last_settle_ts') or '—'}",
                    ]
                )
            )
        small = payload.get("smallcap_shadows") or {}
        if not small.get("present"):
            self.smallcap.setText("no data")
        else:
            sleeves = small.get("sleeves") or {}
            lines = []
            spy = sleeves.get("spy_benchmark") or {}
            for key in ("original_shadow", "variant_rvol_pullback", "spy_benchmark"):
                sleeve = sleeves.get(key) or {}
                label = sleeve.get("label") or key
                if not sleeve.get("present"):
                    lines.append(f"{label}: no data")
                else:
                    extra = ""
                    if key != "spy_benchmark" and spy.get("present"):
                        extra = f" vs SPY ({spy.get('summary') or 'ok'})"
                    lines.append(f"{label}: {sleeve.get('summary') or 'ok'}{extra}")
            self.smallcap.setText("\n".join(lines) if lines else "no data")

    def _fill_rejection_chart(self, rows: list) -> None:
        from PySide6.QtCharts import QBarCategoryAxis, QBarSeries, QBarSet, QValueAxis

        chart = self._reject_chart
        chart.removeAllSeries()
        for axis in list(chart.axes()):
            chart.removeAxis(axis)
        if not rows:
            chart.setTitle("Sniper rejections by filter: no data")
            return
        chart.setTitle("Sniper rejections by filter")
        today = QBarSet("Today")
        week = QBarSet("7d")
        names = []
        peak = 1
        for name, today_n, week_n in rows:
            names.append(str(name))
            today.append(int(today_n))
            week.append(int(week_n))
            peak = max(peak, int(today_n), int(week_n))
        series = QBarSeries()
        series.append(today)
        series.append(week)
        chart.addSeries(series)
        axis_x = QBarCategoryAxis()
        axis_x.append(names)
        chart.addAxis(axis_x, Qt.AlignmentFlag.AlignBottom)
        series.attachAxis(axis_x)
        axis_y = QValueAxis()
        axis_y.setRange(0, peak)
        axis_y.setLabelFormat("%d")
        chart.addAxis(axis_y, Qt.AlignmentFlag.AlignLeft)
        series.attachAxis(axis_y)

    def render(self, status: dict, events: dict) -> None:
        if not status.get("enabled"):
            self.summary.setText(f"{_dot('off')} Trading status is off. Open Setup to turn it on and choose the feed folder.")
        else:
            state = status.get("state", "missing")
            words = {
                "ok": "All good",
                "warn": "Warning",
                "down": "Something is down",
                "stale": "Feed is stale",
                "missing": "No status file",
                "unreadable": "Status file unreadable",
            }
            text = f"{_dot(state)} {html.escape(words.get(state, state))}"
            if status.get("error"):
                text += f" · {html.escape(str(status['error']))}"
            self.summary.setText(text)

        comps = {c["name"]: c for c in status.get("components") or []}
        off = not status.get("enabled")
        for name, light in self.lights.items():
            light.show_component(comps.get(name), "off" if off else "not reported")
        known = {name for name, _ in feed.KNOWN_COMPONENTS}
        extras = [c for n, c in comps.items() if n not in known]
        for comp in extras:
            light = self.extra_lights.get(comp["name"])
            if light is None:
                light = _Light(comp.get("label") or comp["name"])
                self.extra_lights[comp["name"]] = light
                self.extra_row.addWidget(light)
            light.show_component(comp)
        self.extra_host.setVisible(bool(extras))

        if off:
            self.feed_light.state.setText(f"{_dot('off')} Off")
            self.feed_light.detail.setText("")
        else:
            fstate = "ok" if status.get("updated_at") and not status.get("file_stale") else (
                "down" if status.get("updated_at") else "off"
            )
            self.feed_light.state.setText(f"{_dot(fstate)} {html.escape(feed.format_age(status.get('updated_age_s')))}")
            detail = feed.to_eastern(status["updated_at"]) if status.get("updated_at") else str(status.get("path") or "")
            if status.get("schema_note"):
                detail += " · " + str(status["schema_note"])
            self.feed_light.detail.setText(html.escape(detail))

        pnl = status.get("pnl")
        if not pnl:
            self.pnl.setText("No P&L reported.")
        else:
            cur = pnl.get("currency") or "USD"
            lines = [
                f"Live money · realized today: <b>{html.escape(_money(pnl.get('realized_today'), cur))}</b>"
                f" &nbsp; Unrealized: <b>{html.escape(_money(pnl.get('unrealized'), cur))}</b>"
            ]
            for name, item in (pnl.get("by_component") or {}).items():
                label = dict(feed.KNOWN_COMPONENTS).get(name) or name.replace("_", " ")
                bits = [
                    f"realized today {html.escape(_money(item.get('realized_today'), cur))}",
                    f"unrealized {html.escape(_money(item.get('unrealized'), cur))}",
                ]
                if item.get("total") is not None:
                    bits.append(f"total {html.escape(_money(item.get('total'), cur))}")
                if item.get("equity_usd") is not None:
                    bits.append(f"equity {html.escape(_plain_money(item.get('equity_usd'), cur))}")
                if item.get("open_positions") is not None:
                    bits.append(f"open {int(item['open_positions'])}")
                tag = "live" if item.get("live") is True else ("paper" if item.get("live") is False else "")
                lines.append(f"{html.escape(str(label))}{' (' + tag + ')' if tag else ''}: " + ", ".join(bits))
            self.pnl.setText("<br>".join(lines))

        rows = events.get("events") or []
        key = (events.get("generation"), rows[-1]["id"] if rows else None, len(rows), events.get("error"), off)
        if key != self._last_events_key:
            self._last_events_key = key
            self._render_log(rows, events, off)
        try:
            self.ai_picker.refresh()
        except Exception:
            pass

    def _render_log(self, rows: list[dict], events: dict, off: bool) -> None:
        bar = self.log.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        if off:
            self.log.setPlainText("Trading status is off.")
            return
        if not rows:
            self.log.setPlainText(events.get("error") or "No events yet.")
            return
        parts = []
        for e in rows:
            ts = feed.to_eastern(e.get("ts")) if e.get("ts") else ""
            color = LEVEL_COLORS.get(e.get("level"), "#c9d1d9")
            level = html.escape(str(e.get("level") or "").upper())
            level_html = f'<span style="color:{color}">{level:<5}</span>' if color else f"{level:<5}"
            parts.append(
                f'<span style="color:#7a8290">{html.escape(ts)}</span> '
                f"{level_html} "
                f'<span style="color:#6d5fd3">{html.escape(str(e.get("component") or ""))}</span> '
                f"{html.escape(str(e.get('msg') or ''))}"
            )
        self.log.setHtml("<pre style='margin:0'>" + "\n".join(parts) + "</pre>")
        if at_end:
            bar.setValue(bar.maximum())
