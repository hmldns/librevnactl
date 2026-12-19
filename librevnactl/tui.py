"""Textual terminal UI blending tinysactl's look/keys/UnitInput keypad with LibreVNA 2-port VNA + Calibration Wizard."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
import webbrowser

import numpy as np
from rich.text import Text
from textual import on, work
from textual.app import App
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.theme import Theme
from textual.widget import Widget
from textual.widgets import Button, Footer, Input, OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from . import mathlib, render, touchstone
from .config import AppConfig
from .errors import control_error
from .library import default_cal_filename
from .session import SessionStore
from .protocol import (
    DEFAULT_MAX_IFBW,
    DEFAULT_MAX_POWER_DBM,
    DEFAULT_MIN_IFBW,
    DEFAULT_MIN_POWER_DBM,
    format_frequency,
    format_frequency_fixed,
    parse_frequency,
    parse_ifbw,
    parse_power_dbm,
    parse_time_s,
)
from .state import STALE_SECONDS

AMBER, TEAL, ROSE = render.AMBER, render.TEAL, render.ROSE

CHARTS = {
    "1": ("smith", "Smith"),
    "2": ("s11_db", "S11 dB"),
    "3": ("swr", "SWR"),
    "4": ("s21_db", "S21 dB"),
    "5": ("s22_db", "S22 dB"),
    "6": ("s12_db", "S12 dB"),
    "7": ("impedance", "Impedance"),
    "8": ("group_delay", "Group delay"),
    "9": ("tdr", "TDR"),
}
CHART_ORDER = [name for name, _ in CHARTS.values()]
DEFAULT_CHARTS = ("s11_db", "s21_db")

ENTER_KEYS = "enter,ctrl+j"
NUMBER_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")
FREQ_UNITS = (("kHz", "k"), ("MHz", "M"), ("GHz", "G"))
IFBW_UNITS = (("Hz", ""), ("kHz", "k"))
TIME_UNITS = (("ps", "ps"), ("ns", "ns"))


def parse_points(text: str) -> int:
    raw = text.strip().lower().replace("_", "").replace(",", "")
    if not raw:
        raise ValueError("enter an integer 2..50000")
    mult = 1
    if raw.endswith("k"):
        mult = 1000
        raw = raw[:-1]
    val = int(round(float(raw) * mult))
    if not 2 <= val <= 50_000:
        raise ValueError("points must be 2..50000 (<=4501 single hardware sweep)")
    return val


class StateChanged(Message):
    def __init__(self, report: dict):
        super().__init__()
        self.report = report


class SweepArrived(Message):
    def __init__(self, sweep: dict):
        super().__init__()
        self.sweep = sweep


class SweepProgress(Message):
    def __init__(self, progress: dict):
        super().__init__()
        self.progress = progress


class StreamFailed(Message):
    def __init__(self, error):
        super().__init__()
        self.error = error


class ChartWidget(Widget):
    """Lightweight widget displaying pre-rendered Rich Segment rows."""

    DEFAULT_CSS = "ChartWidget { height: 1fr; width: 1fr; min-height: 6; }"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.lines: list[Strip] = []

    def show_rows(self, rows) -> None:
        self.lines = [Strip(row) for row in rows]
        self.refresh()

    def render_line(self, y: int) -> Strip:
        return self.lines[y] if y < len(self.lines) else Strip.blank(self.size.width)


class UnitInput(Input):
    """tinysactl-style instrument keypad: typing a number then k / M / G submits immediately."""

    class UnitPressed(Message):
        def __init__(self, suffix: str):
            super().__init__()
            self.suffix = suffix

    def __init__(self, *args, units=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.units = {suffix.lower(): suffix for _, suffix in units if len(suffix) == 1}

    async def _on_key(self, event):
        ch = (event.character or "").lower()
        if ch in self.units and NUMBER_RE.fullmatch(self.value.strip()):
            event.stop()
            event.prevent_default()
            self.post_message(self.UnitPressed(self.units[ch]))
            return
        await super()._on_key(event)


class ValueScreen(ModalScreen):
    """Validated numeric/unit entry modal with unit tiles and keypad Enter."""

    BINDINGS = [("escape", "cancel", "Cancel"), Binding("ctrl+j", "apply", "Apply", show=False)]
    CSS = """
    ValueScreen { align: center middle; background: transparent; }
    #form { width: 66; max-width: 95%; height: auto; padding: 1 2; border: round $primary; background: ansi_default; }
    #form-title { text-style: bold; color: $primary; margin-bottom: 1; }
    #form-hint { height: auto; margin-bottom: 1; color: $text-muted; }
    #form-error { color: $error; height: auto; min-height: 1; margin-top: 1; }
    #units { height: 3; margin-top: 1; }
    #units Button { margin-right: 1; min-width: 9; }
    #form-buttons { height: 3; align-horizontal: right; margin-top: 1; }
    #form-buttons Button { margin-left: 1; min-width: 10; }
    """

    def __init__(self, title: str, value: str, hint: str, parse, units=()):
        super().__init__()
        self.title_text, self.value, self.hint, self.parse, self.units = title, value, hint, parse, units

    def compose(self):
        with Vertical(id="form"):
            yield Static(self.title_text, id="form-title", markup=False)
            yield Static(self.hint, id="form-hint", markup=False)
            yield UnitInput(self.value, select_on_focus=True, id="value", units=self.units)
            if self.units:
                with Horizontal(id="units"):
                    for idx, (label, _) in enumerate(self.units):
                        yield Button(label, id=f"unit-{idx}", classes="unit", variant="warning")
            yield Static("", id="form-error", markup=False)
            with Horizontal(id="form-buttons"):
                yield Button("Cancel", id="cancel")
                yield Button("Apply", id="apply", variant="primary")

    def on_mount(self):
        self.query_one(Input).focus()

    def submit(self, text: str) -> None:
        try:
            value = self.parse(text.strip())
        except (ValueError, TypeError) as exc:
            self.query_one("#form-error", Static).update(str(exc))
            self.query_one(Input).focus()
            return
        self.dismiss(value)

    @on(Input.Submitted)
    @on(Button.Pressed, "#apply")
    def action_apply(self):
        self.submit(self.query_one(Input).value)

    @on(Button.Pressed, ".unit")
    def unit_tile(self, event):
        _, suffix = self.units[int(event.button.id.removeprefix("unit-"))]
        self.apply_unit(suffix)

    @on(UnitInput.UnitPressed)
    def unit_key(self, message):
        self.apply_unit(message.suffix)

    def apply_unit(self, suffix: str) -> None:
        raw = self.query_one(Input).value.strip().rstrip("HhZzSs").rstrip("kKmMgGpPnN")
        self.submit(raw + suffix)

    @on(Button.Pressed, "#cancel")
    def action_cancel(self):
        self.dismiss(None)


class ChoiceScreen(ModalScreen):
    BINDINGS = [("escape", "cancel", "Cancel"), Binding("ctrl+j", "choose", "Choose", show=False)]
    CSS = """
    ChoiceScreen { align: center middle; background: transparent; }
    #choice { width: 76; max-width: 95%; height: auto; max-height: 80%; padding: 1 2; border: round $primary; background: ansi_default; }
    #choice-title { text-style: bold; color: $primary; margin-bottom: 1; }
    OptionList { height: auto; max-height: 22; background: ansi_default; }
    """

    def __init__(self, title: str, options: list[tuple[str, object]], highlighted: int = 0):
        super().__init__()
        self.title_text, self.options, self.highlighted = title, options, highlighted

    def compose(self):
        with Vertical(id="choice"):
            yield Static(self.title_text, id="choice-title", markup=False)
            yield OptionList(*[Option(Text(label), id=str(i)) for i, (label, _) in enumerate(self.options)])

    def on_mount(self):
        ol = self.query_one(OptionList)
        if self.options:
            ol.highlighted = max(0, min(len(self.options) - 1, self.highlighted))
        ol.focus()

    @on(OptionList.OptionSelected)
    def chosen(self, event):
        self.dismiss(self.options[int(event.option.id)][1])

    def action_choose(self):
        hl = self.query_one(OptionList).highlighted
        if hl is not None and 0 <= hl < len(self.options):
            self.dismiss(self.options[hl][1])

    def action_cancel(self):
        self.dismiss(None)


class CalibrationScreen(ModalScreen):
    """Keyboard-first tabbed LibreVNA format-3 Calibration Manager (default tab: Load)."""

    TABS = (
        ("load", "1 Load"),
        ("librecal", "2 LibreCAL"),
        ("calibrate", "3 Manual"),
        ("save", "4 Save & Kit"),
    )
    LC_PORT_CHOICES = (1, 2, 3, 4, "auto", "unused")
    LC_SWEEP_CHOICES = (1, 3, 5, 10)

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True),
        Binding("q", "close", "Close", priority=True),
        Binding("1", "switch_tab('load')", "Load", priority=True),
        Binding("2", "switch_tab('librecal')", "LibreCAL", priority=True),
        Binding("3", "switch_tab('calibrate')", "Manual", priority=True),
        Binding("4", "switch_tab('save')", "Save/Kit", priority=True),
        Binding("tab", "next_tab(1)", "Next Tab", priority=True),
        Binding("shift+tab", "next_tab(-1)", "Prev Tab", priority=True),
        Binding("right_square_bracket", "next_tab(1)", show=False, priority=True),
        Binding("left_square_bracket", "next_tab(-1)", show=False, priority=True),
        Binding("j", "move_cursor(1)", show=False, priority=True),
        Binding("k", "move_cursor(-1)", show=False, priority=True),
        Binding("t", "toggle_cal", "On/Off", priority=True),
        Binding("e", "edit_setup", "Setup", priority=True),
        Binding("w", "save_cal", "Save", priority=True),
        Binding("x", "clear_cal", "Clear", priority=True),
        Binding("a", "toggle_adopt", show=False, priority=True),
        Binding("l", "load_selected", show=False, priority=True),
        Binding("p", "custom_path", show=False, priority=True),
        Binding("r", "refresh_lists", show=False, priority=True),
        Binding("d,delete", "delete_selected", show=False, priority=True),
        Binding("g,G", "run_librecal", show=False, priority=True),
        Binding("D", "detect_librecal_ports", show=False, priority=True),
        Binding("u", "sync_lc_grid", show=False, priority=True),
        Binding("m", "measure_selected", show=False, priority=True),
        Binding("s", "compute('SOLT')", show=False, priority=True),
        Binding("U", "compute('SOLR')", show=False, priority=True),
        Binding("o", "compute('OSL1')", show=False, priority=True),
        Binding("O", "compute('OSL2')", show=False, priority=True),
        Binding("n", "compute('THRU')", show=False, priority=True),
        Binding("T", "compute('TRL')", show=False, priority=True),
    ]
    CSS = """
    CalibrationScreen { align: center middle; background: transparent; }
    #cal-box { width: 90; max-width: 96%; height: 24; max-height: 94%; padding: 0 2; border: round $primary; background: ansi_default; }
    #cal-title { text-style: bold; color: $primary; width: auto; }
    #cal-tabs { height: 1; margin-top: 0; }
    #cal-tabs Button { margin-right: 1; min-width: 0; padding: 0; }
    #cal-tabs Button.active-tab { background: $primary; color: $background; text-style: bold; }
    #cal-status { margin: 0; height: auto; }
    .cal-pane { height: 1fr; }
    .cal-list { height: 1fr; min-height: 4; border: solid $panel; background: ansi_default; }
    #cal-lc-opts { height: 1fr; min-height: 4; border: solid $panel; background: ansi_default; }
    #cal-lc-opts:disabled { opacity: 0.55; }
    #cal-lc-status { height: auto; margin-bottom: 0; }
    #cal-lc-progress { height: 1; margin-bottom: 0; }
    #cal-manual-grid { height: auto; margin-bottom: 0; color: $text-muted; }
    #cal-details { height: auto; margin-bottom: 0; color: $text-muted; }
    .btn-row { height: 1; margin-top: 0; }
    .btn-row Static { width: auto; padding-top: 0; }
    .btn-row Button { margin-right: 1; min-width: 0; padding: 0; }
    #cal-global-row { height: 1; margin-top: 1; }
    #cal-global-row Button { margin-right: 1; min-width: 0; padding: 0; }
    #cal-keys { margin-top: 0; height: auto; }
    #cal-msg { margin-top: 0; color: $primary; height: auto; }
    #cal-msg.err { color: $error; }
    """

    STEPS = [
        ("Open · Port 1", "Open", {"port": 1}),
        ("Short · Port 1", "Short", {"port": 1}),
        ("Load · Port 1", "Load", {"port": 1}),
        ("Open · Port 2", "Open", {"port": 2}),
        ("Short · Port 2", "Short", {"port": 2}),
        ("Load · Port 2", "Load", {"port": 2}),
        ("Through · Port 1 ↔ Port 2 (SOLT/SOLR)", "Through", {"port1": 1, "port2": 2}),
        ("Isolation (optional · loads on P1 & P2)", "Isolation", {}),
        ("Reflect · Port 1 (TRL)", "Reflect", {"port": 1}),
        ("Reflect · Port 2 (TRL)", "Reflect", {"port": 2}),
        ("Line · Port 1 ↔ Port 2 (TRL)", "Line", {"port1": 1, "port2": 2}),
    ]

    def __init__(self, client, report: dict | None, *, demo: bool = False):
        super().__init__()
        self.client = client
        self.report = report or {}
        self.demo = demo
        self.busy = False
        self.active_tab = "load"
        self.adopt_sweep = True
        self.cal_files: list[dict] = []
        self.calkit_files: list[dict] = []
        self.lc_status: dict = {}
        self.lc_setup: str = ""
        self.lc_start_hz: int | None = None
        self.lc_stop_hz: int | None = None
        self.lc_points: int | None = None
        self.lc_ifbw_hz: int | None = None
        self.lc_power_dbm: float | None = None
        self.lc_port1: int | str = 1
        self.lc_port2: int | str = 2
        self.lc_coeff_set: str = "FACTORY"
        self.lc_sweeps: int = 3
        self.lc_isolation: bool = False
        self.lc_auto_save: bool = True
        self.lc_allow_unstable: bool = False
        self.lc_last_state: str = ""
        self.lc_last_error: str = ""
        self._init_lc_grid_from_report()

    def _init_lc_grid_from_report(self) -> None:
        s = (self.report or {}).get("settings") or {}
        if s.get("start_hz") is not None:
            self.lc_start_hz = int(s["start_hz"])
        if s.get("stop_hz") is not None:
            self.lc_stop_hz = int(s["stop_hz"])
        if s.get("points") is not None:
            self.lc_points = int(s["points"])
        if s.get("ifbw_hz") is not None:
            self.lc_ifbw_hz = int(s["ifbw_hz"])
        if s.get("power_dbm") is not None:
            self.lc_power_dbm = float(s["power_dbm"])

    def compose(self):
        with Vertical(id="cal-box"):
            yield Static("Calibration Manager (LibreVNA format-3 .cal · LibreCAL)", id="cal-title", markup=False)
            with Horizontal(id="cal-tabs"):
                for tid, label in self.TABS:
                    yield Button(Text(label), id=f"tab-{tid}", compact=True, classes="active-tab" if tid == self.active_tab else "")
            yield Static("", id="cal-status", markup=False)

            # Tab 1: Load (default)
            with Vertical(id="pane-load", classes="cal-pane"):
                yield OptionList(id="cal-load-list", classes="cal-list")
                with Horizontal(classes="btn-row"):
                    yield Button(Text("[Enter] Load"), id="btn-load-sel", variant="primary", compact=True)
                    yield Button(Text("[a] Adopt: ON"), id="btn-adopt", compact=True)
                    yield Button(Text("[p] Path"), id="btn-load-path", compact=True)
                    yield Button(Text("[r] Refresh"), id="btn-refresh", compact=True)
                    yield Button(Text("[d] Delete"), id="btn-delete-cal", variant="error", compact=True)

            # Tab 2: LibreCAL Automatic Calibration (New Calibration)
            with Vertical(id="pane-librecal", classes="cal-pane"):
                yield Static("Checking LibreCAL status…", id="cal-lc-status", markup=False)
                yield Static("", id="cal-lc-progress", markup=False)
                yield OptionList(id="cal-lc-opts")
                with Horizontal(classes="btn-row"):
                    yield Button(Text("[g] Auto-Cal"), id="btn-lc-run", variant="primary", compact=True)
                    yield Button(Text("[D] Detect"), id="btn-lc-detect", compact=True)
                    yield Button(Text("[e] New Setup"), id="btn-lc-setup", compact=True)
                    yield Button(Text("[u] UI Grid"), id="btn-lc-grid", compact=True)
                    yield Button(Text("[r] Refresh"), id="btn-lc-refresh", compact=True)

            # Tab 3: Manual Calibrate (Measure & Compute)
            with Vertical(id="pane-calibrate", classes="cal-pane"):
                yield Static("", id="cal-manual-grid", markup=False)
                yield OptionList(id="cal-steps", classes="cal-list")
                with Horizontal(classes="btn-row"):
                    yield Button(Text("[m] Measure"), id="btn-measure", variant="warning", compact=True)
                    yield Button(Text("[s] SOLT"), id="btn-solt12", variant="primary", compact=True)
                    yield Button(Text("[U] SOLR"), id="btn-solr", variant="primary", compact=True)
                    yield Button(Text("[o] OSL1"), id="btn-osl1", compact=True)
                    yield Button(Text("[O] OSL2"), id="btn-osl2", compact=True)
                    yield Button(Text("[n] Thru"), id="btn-thru", compact=True)
                    yield Button(Text("[T] TRL"), id="btn-trl", compact=True)
                if self.demo:
                    with Horizontal(classes="btn-row"):
                        yield Static("Demo: ", markup=False)
                        for name in ("dut", "open", "short", "load", "thru", "isolation"):
                            yield Button(Text(name.upper()), id=f"demo-{name}", compact=True)

            # Tab 4: Save & Calkit (Current Loaded Calibration)
            with Vertical(id="pane-save", classes="cal-pane"):
                yield Static("", id="cal-details", markup=False)
                yield OptionList(id="cal-kit-list", classes="cal-list")
                with Horizontal(classes="btn-row"):
                    yield Button(Text("[e] Rename Setup"), id="btn-setup", compact=True)
                    yield Button(Text("[w] Save .cal"), id="btn-save", variant="success", compact=True)
                    yield Button(Text("[Enter] Load Kit"), id="btn-load-kit", variant="primary", compact=True)
                    yield Button(Text("[p] Kit Path"), id="btn-kit-path", compact=True)
                    yield Button(Text("[r] Refresh"), id="btn-refresh-kit", compact=True)

            with Horizontal(id="cal-global-row"):
                yield Button(Text("[t] On/Off"), id="btn-toggle", compact=True)
                yield Button(Text("[x] Clear"), id="btn-clear", variant="error", compact=True)
                yield Button(Text("[q] Close"), id="btn-close", compact=True)

            yield Static("", id="cal-keys", markup=False)
            yield Static("Loading calibration library…", id="cal-msg", markup=False)

    async def on_mount(self):
        self._sync_tabs()
        self._refresh_view()
        await self._refresh_lists(quiet=True)
        self._focus_active_list()

    def _cal_data(self) -> dict:
        return (self.report or {}).get("calibration") or {}

    def _active_list(self) -> OptionList:
        lid = {
            "load": "#cal-load-list",
            "librecal": "#cal-lc-opts",
            "calibrate": "#cal-steps",
            "save": "#cal-kit-list",
        }[self.active_tab]
        return self.query_one(lid, OptionList)

    def _focus_active_list(self) -> None:
        self._active_list().focus()

    def _sync_tabs(self) -> None:
        for tid, _ in self.TABS:
            active = tid == self.active_tab
            self.query_one(f"#pane-{tid}").styles.display = "block" if active else "none"
            btn = self.query_one(f"#tab-{tid}", Button)
            btn.set_class(active, "active-tab")
        self._refresh_keybar()
        self._sync_busy_ui()

    def _sync_busy_ui(self) -> None:
        ac = self._cal_data().get("auto_cal")
        locked = bool(self.busy or (isinstance(ac, dict) and ac.get("running")))
        self.query_one("#cal-lc-opts", OptionList).disabled = locked
        for bid in ("#btn-lc-run", "#btn-lc-detect", "#btn-lc-setup", "#btn-lc-grid", "#btn-lc-refresh", "#btn-toggle", "#btn-clear"):
            self.query_one(bid, Button).disabled = locked
        for tid, _ in self.TABS:
            self.query_one(f"#tab-{tid}", Button).disabled = locked

    def _refresh_keybar(self) -> None:
        bar = Text()

        def kv(k: str, desc: str):
            bar.append(k, style=f"bold {AMBER}")
            bar.append(f" {desc}  ", style="dim")

        kv("1-4/Tab", "tabs")
        kv("↑↓/jk", "select")
        if self.active_tab == "load":
            kv("Enter/l", "load")
            kv("a", f"adopt={'ON' if self.adopt_sweep else 'OFF'}")
            kv("p", "path")
            kv("d", "delete")
            kv("r", "refresh")
        elif self.active_tab == "librecal":
            kv("Enter", "edit/cycle")
            kv("g", "auto-cal")
            kv("D", "detect")
            kv("e", "new setup")
            kv("u", "UI grid")
            kv("r", "refresh")
        elif self.active_tab == "calibrate":
            kv("Enter/m", "measure")
            kv("s", "SOLT")
            kv("U", "SOLR")
            kv("o/O", "OSL1/2")
            kv("n", "Thru")
            kv("T", "TRL")
        else:
            kv("e", "rename setup")
            kv("w", "save .cal")
            kv("Enter", "load kit")
            kv("p", "kit path")
        kv("t", "on/off")
        kv("x", "clear")
        kv("Esc", "close")
        self.query_one("#cal-keys", Static).update(bar)

    def _has_meas(self, mtype: str, extra: dict) -> dict | None:
        info = self._cal_data().get("info") or {}
        for m in info.get("measurements") or []:
            if m.get("type") != mtype:
                continue
            if "port" in extra and m.get("port") != extra["port"]:
                continue
            if "port1" in extra and not (
                (m.get("port1") == extra["port1"] and m.get("port2") == extra["port2"])
                or (m.get("port1") == extra["port2"] and m.get("port2") == extra["port1"])
            ):
                continue
            return m
        return None

    @staticmethod
    def _fmt_lc_port(val: int | str) -> str:
        if val == "auto":
            return "Auto-detect"
        if val == "unused":
            return "Unused (1-port)"
        return f"LibreCAL Port {val}"

    def _refresh_view(self) -> None:
        cal = self._cal_data()
        info = cal.get("info") or {}
        calkit = info.get("calkit") or {}
        s = (self.report or {}).get("settings") or {}
        setup_name = str(cal.get("setup") or "")
        status = Text()
        state = "ON" if cal.get("enabled") else "OFF"
        status.append("Active cal: ", style="dim")
        status.append(f"{state}  ", style=f"bold {TEAL if cal.get('enabled') else ROSE}")
        status.append(f"{cal.get('type', 'None')} {cal.get('ports') or []}  ", style="bold")
        status.append(f"{(cal.get('interpolation') or 'none').upper()}  ", style=AMBER)
        if info.get("start_hz") is not None:
            status.append(
                f"{format_frequency(info['start_hz'], unit=True)}–{format_frequency(info['stop_hz'], unit=True)} "
                f"({info.get('points', 0)} pts)  ",
                style="dim",
            )
        if setup_name:
            status.append(f"Setup: {setup_name}  ", style=TEAL)
        if cal.get("source"):
            status.append(f"File: {Path(cal['source']).name}", style="dim")
        self.query_one("#cal-status", Static).update(status)

        self.query_one("#btn-adopt", Button).label = Text(f"[a] Adopt: {'ON' if self.adopt_sweep else 'OFF'}")

        # Tab 1: Load list
        ol_load = self.query_one("#cal-load-list", OptionList)
        prev_load = ol_load.highlighted
        active_src = str(Path(cal["source"]).resolve()) if cal.get("source") and Path(cal["source"]).exists() else cal.get("source")
        ol_load.clear_options()
        active_idx = None
        if not self.cal_files:
            ol_load.add_option(Option(Text("  (No .cal files found in library or ./calibrations — press [2] LibreCAL, [3] Manual, or [p] path)"), disabled=True))
        else:
            for idx, c in enumerate(self.cal_files):
                cpath = str(Path(c["path"]).resolve()) if Path(c["path"]).exists() else c["path"]
                is_cur = bool(active_src and cpath == active_src)
                if is_cur:
                    active_idx = idx
                star = "★" if is_cur else " "
                rng = (
                    f"{format_frequency(c['start_hz'])}–{format_frequency(c['stop_hz'])}"
                    if c.get("start_hz") is not None and c.get("stop_hz") is not None
                    else "?"
                )
                ports_s = ",".join(str(p) for p in (c.get("ports") or []))
                is_ecal = str(c.get("calkit_manufacturer") or "").startswith("LibreCAL")
                tag = "eCal" if is_ecal else ("lib" if c.get("in_library") else "dir")
                setup_tag = f" ({c['setup']})" if c.get("setup") else ""
                label_str = f"{c['name']}{setup_tag}"
                line = f"{star} {label_str[:34]:34s} {str(c.get('type') or '?'):5s}[{ports_s:3s}] {rng:17s} {c.get('points', 0):4d}pt [{tag}]"
                ol_load.add_option(Option(Text(line), id=str(idx)))
            target_hl = active_idx if prev_load is None and active_idx is not None else (prev_load or 0)
            ol_load.highlighted = max(0, min(len(self.cal_files) - 1, target_hl))

        # Tab 2: LibreCAL status + live progress bar + NEW calibration options
        lc = self.lc_status or {}
        lc_txt = Text()
        auto_cal = cal.get("auto_cal")
        ac_running = bool(self.busy or (isinstance(auto_cal, dict) and auto_cal.get("running")))
        if lc.get("connected"):
            stable = bool(lc.get("stabilized"))
            lc_txt.append("LibreCAL READY  " if stable else "LibreCAL HEATING  ", style=f"bold {TEAL if stable else AMBER}")
            lc_txt.append(f"SN {lc.get('serial', '?')} · FW {lc.get('firmware', '?')} · ", style="bold")
            lc_txt.append(f"{lc.get('temperature_c', 0.0):.1f}°C ({lc.get('heater_power_w', 0.0):.2f}W) · ", style=TEAL if stable else AMBER)
            lc_txt.append(f"via {lc.get('transport', '?')}", style="dim")
            if lc.get("factory_delay_warning"):
                lc_txt.append("  [THRU erratum SN]", style=f"bold {ROSE}")
        elif lc.get("detected"):
            err = lc.get("error") or {}
            lc_txt.append("LibreCAL DETECTED (NO ACCESS)  ", style=f"bold {ROSE}")
            lc_txt.append(err.get("message") or "Run: sudo ~/.local/bin/librevnactl permissions install", style="dim")
        else:
            lc_txt.append("LibreCAL NOT DETECTED  ", style=f"bold {AMBER}")
            lc_txt.append("Connect LibreCAL via USB and press [r] to refresh.", style="dim")
        self.query_one("#cal-lc-status", Static).update(lc_txt)

        prog = Text()
        bar_w = 22
        if ac_running:
            pct = int((auto_cal or {}).get("percent") or 0)
            pct = max(0, min(100, pct))
            filled = int(round(bar_w * pct / 100.0))
            step_msg = str((auto_cal or {}).get("message") or self.lc_last_state or "Running automatic calibration…")
            prog.append("RUN  ", style=f"bold {AMBER}")
            prog.append("█" * filled, style=TEAL)
            prog.append("░" * (bar_w - filled), style="dim")
            prog.append(f" {pct:3d}%  ", style="bold")
            prog.append(step_msg[:48], style="")
        elif self.lc_last_error:
            prog.append("ERR  ", style=f"bold {ROSE}")
            prog.append(self.lc_last_error[:78], style=ROSE)
        elif self.lc_last_state:
            prog.append("DONE ", style=f"bold {TEAL}")
            prog.append("█" * bar_w, style=TEAL)
            prog.append(" 100%  ", style="bold")
            prog.append(self.lc_last_state[:48], style=TEAL)
        else:
            prog.append("IDLE ", style="dim")
            prog.append("░" * bar_w, style="dim")
            prog.append("   0%  ", style="dim")
            prog.append("Press [g] to run Auto-Cal · [Enter] to edit row", style="dim")
        self.query_one("#cal-lc-progress", Static).update(prog)

        f0 = self.lc_start_hz if self.lc_start_hz is not None else int(s.get("start_hz", 100_000))
        f1 = self.lc_stop_hz if self.lc_stop_hz is not None else int(s.get("stop_hz", 6_000_000_000))
        pts = self.lc_points if self.lc_points is not None else int(s.get("points", 501))
        ifbw = self.lc_ifbw_hz if self.lc_ifbw_hz is not None else int(s.get("ifbw_hz", 5000))
        pwr = self.lc_power_dbm if self.lc_power_dbm is not None else float(s.get("power_dbm", -10.0))
        used_ports = [p for p, v in ((1, self.lc_port1), (2, self.lc_port2)) if v != "unused"]
        cal_kind = "SOLT" if len(used_ports) == 2 else "OSL"
        save_preview = default_cal_filename(cal_kind, used_ports or [1, 2], f0, f1, pts, setup_name=self.lc_setup)
        pts_warn = "  ⚠ segmented (>4501, slow)" if pts > 4501 else ""

        ol_lc = self.query_one("#cal-lc-opts", OptionList)
        prev_lc = ol_lc.highlighted or 0
        ol_lc.clear_options()
        lc_rows = [
            f"New cal setup     : {self.lc_setup or '(none — Enter or [e] to name; spaces -> _)'}",
            f"Start frequency   : {format_frequency(f0, unit=True)}",
            f"Stop frequency    : {format_frequency(f1, unit=True)}",
            f"Sweep points      : {pts}{pts_warn}",
            f"IFBW / Power      : {format_frequency(ifbw, unit=True)} · {pwr:g} dBm",
            f"VNA Port 1  →     : {self._fmt_lc_port(self.lc_port1)}",
            f"VNA Port 2  →     : {self._fmt_lc_port(self.lc_port2)}",
            f"Coefficient set   : {self.lc_coeff_set}",
            f"Sweeps / standard : {self.lc_sweeps}×",
            f"2-port isolation  : {'ON (measure during LOAD)' if self.lc_isolation else 'OFF'}",
            f"Auto-save .cal    : {'ON → ' + save_preview if self.lc_auto_save else 'OFF'}",
            f"Allow heating temp: {'ON (override thermal lock)' if self.lc_allow_unstable else 'OFF (wait for STABLE)'}",
        ]
        for idx, row in enumerate(lc_rows):
            ol_lc.add_option(Option(Text(row), id=str(idx)))
        ol_lc.highlighted = max(0, min(len(lc_rows) - 1, prev_lc))

        # Tab 3: Manual Measure steps + active sweep grid summary
        ui_grid = (
            f"New manual cal grid (from main UI): "
            f"{format_frequency(s.get('start_hz', 0), unit=True)}–{format_frequency(s.get('stop_hz', 0), unit=True)} · "
            f"{s.get('points', 501)} pt · IFBW {format_frequency(s.get('ifbw_hz', 5000), unit=True)} · "
            f"{s.get('power_dbm', -10):g} dBm"
        )
        self.query_one("#cal-manual-grid", Static).update(ui_grid)
        ol_steps = self.query_one("#cal-steps", OptionList)
        prev_step = ol_steps.highlighted or 0
        ol_steps.clear_options()
        for idx, (label, mtype, extra) in enumerate(self.STEPS):
            found = self._has_meas(mtype, extra)
            if found:
                mark = f"✓ {label:42s} {found.get('points', 0):4d} pts ({format_frequency(found.get('start_hz', 0))}–{format_frequency(found.get('stop_hz', 0))})"
            else:
                mark = f"○ {label:42s} (not measured)"
            ol_steps.add_option(Option(Text(mark), id=str(idx)))
        ol_steps.highlighted = min(prev_step, len(self.STEPS) - 1)

        # Tab 4: Save & Calkit (Current Loaded Calibration)
        cparams = cal.get("params") or {}
        param_bits = []
        if cparams.get("source"):
            param_bits.append(f"src={cparams['source']}")
        if cparams.get("ifbw_hz"):
            param_bits.append(f"IFBW={format_frequency(cparams['ifbw_hz'], unit=True)}")
        if cparams.get("power_dbm") is not None:
            param_bits.append(f"Pwr={cparams['power_dbm']:.1f}dBm")
        if cparams.get("sweeps_per_standard"):
            param_bits.append(f"{cparams['sweeps_per_standard']}×/std")
        lc_meta = cparams.get("librecal")
        if isinstance(lc_meta, dict):
            pm = lc_meta.get("port_map") or {}
            pm_s = ",".join(f"{k.upper()}→{v}" for k, v in sorted(pm.items()))
            param_bits.append(f"LibreCAL({lc_meta.get('coeff_set', 'FACTORY')} {pm_s} {lc_meta.get('temperature_c', '?')}°C)")
        solr_meta = cparams.get("solr")
        if isinstance(solr_meta, dict):
            thrus = solr_meta.get("throughs") or []
            if thrus:
                t0 = thrus[0]
                param_bits.append(
                    f"SOLR(thru ~{float(t0.get('estimated_delay_ps', 0.0)):.1f}ps, "
                    f"S21 {float(t0.get('s21_min_db', 0.0)):.1f}..{float(t0.get('s21_max_db', 0.0)):.1f}dB)"
                )
        details = (
            f"Current setup: {setup_name or '(none — press [e] to rename & update .cal metadata)'}\n"
            f"Active file:   {cal.get('source') or '(unsaved / none)'}\n"
            f"Active kit:    {calkit.get('description') or 'Default ideal kit'}"
            + (f" ({cal['calkit_source']})" if cal.get("calkit_source") else "")
            + f"  ·  Standards: {len(info.get('measurements') or [])}"
            + (f"\nCal params:    {' · '.join(param_bits)}" if param_bits else "")
        )
        self.query_one("#cal-details", Static).update(details)
        ol_kit = self.query_one("#cal-kit-list", OptionList)
        prev_kit = ol_kit.highlighted or 0
        ol_kit.clear_options()
        if not self.calkit_files:
            ol_kit.add_option(Option(Text("  (No .calkit files in ~/.local/share/librevnactl/calkits — press [p] to load from path)"), disabled=True))
        else:
            cur_kit = cal.get("calkit_source")
            for idx, ck in enumerate(self.calkit_files):
                star = "★" if (cur_kit and str(Path(ck["path"]).resolve()) == str(Path(cur_kit).resolve())) else " "
                desc = ck.get("description") or ck.get("manufacturer") or ""
                ol_kit.add_option(Option(Text(f"{star} {ck['name']:28s} {desc} ({ck.get('standards', 0)} stds)"), id=str(idx)))
            ol_kit.highlighted = max(0, min(len(self.calkit_files) - 1, prev_kit))
        self._refresh_keybar()
        self._sync_busy_ui()

    def _msg(self, text: str, *, err: bool = False) -> None:
        w = self.query_one("#cal-msg", Static)
        w.update(text)
        w.set_class(err, "err")

    async def _refresh_lists(self, *, quiet: bool = False) -> None:
        try:
            cal_res, kit_res, rep, lc_res = await asyncio.gather(
                asyncio.to_thread(self.client.request, "cal_list", {}),
                asyncio.to_thread(self.client.request, "calkit_list", {}),
                asyncio.to_thread(self.client.request, "describe", {}),
                asyncio.to_thread(self.client.request, "librecal_status", {}),
            )
            self.cal_files = cal_res.get("calibrations") or []
            self.calkit_files = kit_res.get("calkits") or []
            self.report = rep
            if self.lc_start_hz is None or self.lc_points is None:
                self._init_lc_grid_from_report()
            self.lc_status = lc_res or {}
            sets = self.lc_status.get("coeff_sets") or []
            if sets and self.lc_coeff_set not in sets:
                self.lc_coeff_set = sets[0]
            self._refresh_view()
            if not quiet:
                lc_note = (
                    f", LibreCAL {self.lc_status.get('temperature_c', 0):.1f}°C "
                    f"({'STABLE' if self.lc_status.get('stabilized') else 'HEATING'})"
                    if self.lc_status.get("connected")
                    else ""
                )
                self._msg(f"Found {len(self.cal_files)} .cal, {len(self.calkit_files)} .calkit{lc_note}.")
            else:
                self._msg(
                    f"Ready — {len(self.cal_files)} .cal file(s). Enter/l load · 2 LibreCAL · 3 Manual · 4 Save/Kit."
                )
        except Exception as exc:
            err = control_error(exc)
            self._msg(f"{err.code}: {err.message}", err=True)

    async def _run_op(self, op: str, params: dict, ok_msg: str, *, refresh_files: bool = False) -> bool:
        if self.busy:
            return False
        self.busy = True
        self._msg(f"Running {op}…")
        try:
            await asyncio.to_thread(self.client.request, op, params)
            self.report = await asyncio.to_thread(self.client.request, "describe", {})
            if refresh_files:
                cal_res = await asyncio.to_thread(self.client.request, "cal_list", {})
                self.cal_files = cal_res.get("calibrations") or []
            self._refresh_view()
            self._msg(ok_msg)
            return True
        except Exception as exc:
            err = control_error(exc)
            self._msg(f"{err.code}: {err.message}", err=True)
            return False
        finally:
            self.busy = False

    # -- keyboard & button actions -------------------------------------------------------

    def action_switch_tab(self, tab: str) -> None:
        if self.app.screen is not self or self.busy or tab not in ("load", "librecal", "calibrate", "save"):
            return
        self.active_tab = tab
        self._sync_tabs()
        self._focus_active_list()

    def action_next_tab(self, step: int) -> None:
        if self.app.screen is not self or self.busy:
            return
        order = [tid for tid, _ in self.TABS]
        idx = (order.index(self.active_tab) + int(step)) % len(order)
        self.action_switch_tab(order[idx])

    def action_move_cursor(self, delta: int) -> None:
        if self.app.screen is not self or self.busy:
            return
        ol = self._active_list()
        if delta > 0:
            ol.action_cursor_down()
        else:
            ol.action_cursor_up()

    def action_sync_lc_grid(self) -> None:
        if self.app.screen is not self or self.active_tab != "librecal" or self.busy:
            return
        self._init_lc_grid_from_report()
        self._refresh_view()
        self._msg("Synced LibreCAL start/stop/points/IFBW/power from current UI sweep.")

    def _edit_new_lc_setup(self) -> None:
        if self.busy:
            return
        def _done(val):
            if val is not None:
                self.lc_setup = val.strip()
                self._refresh_view()
                self._msg(
                    f"New cal setup → {self.lc_setup!r} (will save with '_' for spaces when Auto-Cal runs)."
                    if self.lc_setup
                    else "Cleared new calibration setup name."
                )

        self.app.push_screen(
            ValueScreen(
                "New LibreCAL Calibration Setup Name",
                self.lc_setup,
                "Name for the NEW calibration (does not change currently loaded cal; spaces -> '_' in filename).",
                lambda t: t.strip(),
            ),
            _done,
        )

    def action_edit_setup(self) -> None:
        if self.app.screen is not self or self.busy:
            return
        if self.active_tab == "librecal":
            self._edit_new_lc_setup()
            return
        current = str(self._cal_data().get("setup") or "")

        async def _done(val):
            if val is not None:
                clean = val.strip()
                await self._run_op(
                    "cal_setup",
                    {"setup": clean, "save_file": True},
                    f"Renamed current calibration setup → {clean!r} (metadata saved)."
                    if clean
                    else "Cleared current calibration setup name.",
                    refresh_files=True,
                )

        self.app.push_screen(
            ValueScreen(
                "Rename Current Calibration Setup",
                current,
                "Updates setup metadata on the CURRENT loaded calibration & saves to its .cal file at once.",
                lambda t: t.strip(),
            ),
            _done,
        )

    def _activate_lc_option(self) -> None:
        if self.busy:
            return
        ol = self.query_one("#cal-lc-opts", OptionList)
        hl = ol.highlighted
        if hl is None:
            return
        s = (self.report or {}).get("settings") or {}
        if hl == 0:
            self._edit_new_lc_setup()
            return
        if hl == 1:
            cur = self.lc_start_hz if self.lc_start_hz is not None else int(s.get("start_hz", 100_000))

            def _set_start(v):
                if v is not None:
                    self.lc_start_hz = int(v)
                    self._refresh_view()

            self.app.push_screen(
                ValueScreen("New Cal Start Frequency", format_frequency(cur), "Type number then k / M / G.", parse_frequency, FREQ_UNITS),
                _set_start,
            )
            return
        if hl == 2:
            cur = self.lc_stop_hz if self.lc_stop_hz is not None else int(s.get("stop_hz", 6_000_000_000))

            def _set_stop(v):
                if v is not None:
                    self.lc_stop_hz = int(v)
                    self._refresh_view()

            self.app.push_screen(
                ValueScreen("New Cal Stop Frequency", format_frequency(cur), "Type number then k / M / G.", parse_frequency, FREQ_UNITS),
                _set_stop,
            )
            return
        if hl == 3:
            cur = self.lc_points if self.lc_points is not None else int(s.get("points", 501))

            def _set_pts(v):
                if v is not None:
                    self.lc_points = int(v)
                    self._refresh_view()

            self.app.push_screen(
                ValueScreen("New Cal Sweep Points", str(cur), "2..4501 hardware single sweep (>4501 segmented; e.g. 501 or 2k).", parse_points),
                _set_pts,
            )
            return
        if hl == 4:
            cur_ifbw = self.lc_ifbw_hz if self.lc_ifbw_hz is not None else int(s.get("ifbw_hz", 5000))

            def _set_ifbw(v):
                if v is not None:
                    self.lc_ifbw_hz = int(v)
                    self._refresh_view()

            self.app.push_screen(
                ValueScreen("New Cal IF Bandwidth", format_frequency(cur_ifbw), f"{DEFAULT_MIN_IFBW} Hz – {DEFAULT_MAX_IFBW} Hz.", parse_ifbw, IFBW_UNITS),
                _set_ifbw,
            )
            return
        if hl == 5:
            idx = (self.LC_PORT_CHOICES.index(self.lc_port1) + 1) % len(self.LC_PORT_CHOICES)
            self.lc_port1 = self.LC_PORT_CHOICES[idx]
        elif hl == 6:
            idx = (self.LC_PORT_CHOICES.index(self.lc_port2) + 1) % len(self.LC_PORT_CHOICES)
            self.lc_port2 = self.LC_PORT_CHOICES[idx]
        elif hl == 7:
            sets = self.lc_status.get("coeff_sets") or ["FACTORY"]
            idx = (sets.index(self.lc_coeff_set) + 1) % len(sets) if self.lc_coeff_set in sets else 0
            self.lc_coeff_set = sets[idx]
        elif hl == 8:
            idx = (self.LC_SWEEP_CHOICES.index(self.lc_sweeps) + 1) % len(self.LC_SWEEP_CHOICES)
            self.lc_sweeps = self.LC_SWEEP_CHOICES[idx]
        elif hl == 9:
            self.lc_isolation = not self.lc_isolation
        elif hl == 10:
            self.lc_auto_save = not self.lc_auto_save
        elif hl == 11:
            self.lc_allow_unstable = not self.lc_allow_unstable
        self._refresh_view()

    async def action_detect_librecal_ports(self) -> None:
        if self.app.screen is not self or self.active_tab != "librecal" or self.busy:
            return
        self.busy = True
        self.lc_last_error = ""
        self.lc_last_state = "Auto-detecting LibreCAL port connections…"
        self._refresh_view()
        self._msg("Auto-detecting LibreCAL port connections…")
        try:
            res = await asyncio.to_thread(self.client.request, "librecal_detect_ports", {})
            self.lc_port1 = res.get("port1", "unused")
            self.lc_port2 = res.get("port2", "unused")
            self.lc_last_state = ""
            self._msg(f"Detected wiring: VNA P1 → {self._fmt_lc_port(self.lc_port1)}, VNA P2 → {self._fmt_lc_port(self.lc_port2)}.")
        except Exception as exc:
            err = control_error(exc)
            self.lc_last_error = f"{err.code}: {err.message}"
            self._msg(f"{err.code}: {err.message}", err=True)
        finally:
            self.busy = False
            self._refresh_view()

    async def action_run_librecal(self) -> None:
        if self.app.screen is not self or self.active_tab != "librecal" or self.busy:
            return
        self.busy = True
        self.lc_last_error = ""
        self.lc_last_state = "Starting automatic LibreCAL calibration…"
        self._refresh_view()
        self._msg("Starting automatic LibreCAL calibration…")
        params: dict = {
            "port1": self.lc_port1,
            "port2": self.lc_port2,
            "coeff_set": self.lc_coeff_set,
            "sweeps": self.lc_sweeps,
            "setup": self.lc_setup,
            "allow_unstable_temp": self.lc_allow_unstable,
            "include_isolation": self.lc_isolation,
            "save": self.lc_auto_save,
            "replace": True,
        }
        if self.lc_start_hz is not None:
            params["start"] = self.lc_start_hz
        if self.lc_stop_hz is not None:
            params["stop"] = self.lc_stop_hz
        if self.lc_points is not None:
            params["points"] = self.lc_points
        if self.lc_ifbw_hz is not None:
            params["ifbw"] = self.lc_ifbw_hz
        if self.lc_power_dbm is not None:
            params["power_dbm"] = self.lc_power_dbm
        task = asyncio.create_task(asyncio.to_thread(self.client.request, "cal_librecal", params))
        try:
            while not task.done():
                await asyncio.sleep(0.25)
                if task.done():
                    break
                try:
                    rep = await asyncio.to_thread(self.client.request, "describe", {})
                    self.report = rep
                    if self.is_mounted:
                        self._refresh_view()
                        ac = (rep.get("calibration") or {}).get("auto_cal") or {}
                        if ac.get("message"):
                            self._msg(f"[{ac.get('percent', 0)}%] {ac['message']}")
                except Exception:
                    pass
            res = await task
            self.report = await asyncio.to_thread(self.client.request, "describe", {})
            cal_res = await asyncio.to_thread(self.client.request, "cal_list", {})
            self.cal_files = cal_res.get("calibrations") or []
            self.lc_status = await asyncio.to_thread(self.client.request, "librecal_status", {})
            saved = res.get("saved")
            saved_note = f"Saved {Path(saved).name}" if saved else "Active in memory"
            self.lc_last_state = saved_note
            if self.is_mounted:
                self._msg(f"LibreCAL auto-calibration complete & active! {saved_note}.")
        except Exception as exc:
            err = control_error(exc)
            self.lc_last_state = ""
            self.lc_last_error = f"{err.code}: {err.message}"
            if self.is_mounted:
                self._msg(f"{err.code}: {err.message}", err=True)
        finally:
            self.busy = False
            if self.is_mounted:
                self._refresh_view()
                self._focus_active_list()

    def action_toggle_adopt(self) -> None:
        if self.app.screen is not self or self.active_tab != "load":
            return
        self.adopt_sweep = not self.adopt_sweep
        self._refresh_view()
        self._msg(f"Adopt sweep grid on load: {'ON' if self.adopt_sweep else 'OFF'}.")

    async def action_load_selected(self) -> None:
        if self.app.screen is not self or self.active_tab != "load":
            return
        if not self.cal_files:
            self._msg("No .cal files listed — press [p] to enter a path.", err=True)
            return
        hl = self.query_one("#cal-load-list", OptionList).highlighted
        if hl is None or not (0 <= hl < len(self.cal_files)):
            return
        entry = self.cal_files[hl]
        await self._run_op(
            "cal_load",
            {"path": entry["path"], "adopt_sweep": self.adopt_sweep},
            f"Loaded {entry['name']}.cal" + (" (adopted sweep grid)." if self.adopt_sweep else " (kept current sweep)."),
        )

    async def action_delete_selected(self) -> None:
        if self.app.screen is not self or self.active_tab != "load":
            return
        if not self.cal_files:
            return
        hl = self.query_one("#cal-load-list", OptionList).highlighted
        if hl is None or not (0 <= hl < len(self.cal_files)):
            return
        entry = self.cal_files[hl]
        if not entry.get("in_library"):
            self._msg(f"{entry['name']}.cal is outside the user library; delete it from the filesystem.", err=True)
            return
        await self._run_op("cal_delete", {"name": entry["name"]}, f"Deleted {entry['name']}.cal from library.", refresh_files=True)

    def action_custom_path(self) -> None:
        if self.app.screen is not self:
            return
        if self.active_tab == "save":
            self._prompt_calkit_path()
            return
        if self.active_tab != "load":
            return

        async def _done(path):
            if path:
                await self._run_op(
                    "cal_load",
                    {"path": path, "adopt_sweep": self.adopt_sweep},
                    f"Loaded {Path(path).name}.",
                    refresh_files=True,
                )

        self.app.push_screen(
            ValueScreen(
                "Load LibreVNA format-3 .cal file",
                "",
                "Enter path to .cal file or calibration library name.",
                lambda t: t if t else (_ for _ in ()).throw(ValueError("enter a path or name")),
            ),
            _done,
        )

    def _prompt_calkit_path(self) -> None:
        async def _done(path):
            if path:
                await self._run_op("cal_calkit_load", {"path": path}, f"Loaded calkit {Path(path).name}.")

        self.app.push_screen(
            ValueScreen(
                "Load LibreVNA .calkit file",
                "",
                "Enter path to .calkit file or library name.",
                lambda t: t if t else (_ for _ in ()).throw(ValueError("enter a path or name")),
            ),
            _done,
        )

    async def _load_selected_calkit(self) -> None:
        if not self.calkit_files:
            self._prompt_calkit_path()
            return
        hl = self.query_one("#cal-kit-list", OptionList).highlighted
        if hl is None or not (0 <= hl < len(self.calkit_files)):
            return
        ck = self.calkit_files[hl]
        await self._run_op("cal_calkit_load", {"path": ck["path"]}, f"Loaded calkit {ck['name']}.")

    async def action_refresh_lists(self) -> None:
        if self.app.screen is not self or self.busy:
            return
        await self._refresh_lists(quiet=False)

    async def action_measure_selected(self) -> None:
        if self.app.screen is not self or self.active_tab != "calibrate":
            return
        ol = self.query_one("#cal-steps", OptionList)
        hl = ol.highlighted
        if hl is None:
            return
        label, mtype, extra = self.STEPS[hl]
        ok = await self._run_op("cal_measure", {"type": mtype, "sweeps": 3, **extra}, f"Measured {label}.")
        if ok:
            # Advance highlight to next unmeasured step for fluid keyboard-only calibration
            for nxt in range(hl + 1, len(self.STEPS)):
                _, nt, ne = self.STEPS[nxt]
                if not self._has_meas(nt, ne):
                    ol.highlighted = nxt
                    break

    async def action_compute(self, kind: str) -> None:
        if self.app.screen is not self or self.active_tab != "calibrate" or self.busy:
            return
        mapping = {
            "SOLT": ("SOLT", [1, 2], "Computed & enabled 2-port SOLT calibration."),
            "SOLR": ("SOLR", [1, 2], "Computed & enabled 2-port SOLR (Unknown Through) calibration."),
            "OSL1": ("OSL", [1], "Computed & enabled Port 1 OSL calibration."),
            "OSL2": ("OSL", [2], "Computed & enabled Port 2 OSL calibration."),
            "THRU": ("ThroughNormalization", [1, 2], "Computed & enabled Through Normalization."),
            "TRL": ("TRL", [1, 2], "Computed & enabled 2-port TRL calibration."),
        }
        cal_type, ports, ok_msg = mapping[kind]
        ok = await self._run_op("cal_compute", {"type": cal_type, "ports": ports}, ok_msg)
        if ok and kind == "SOLR":
            thrus = ((self._cal_data().get("info") or {}).get("solr") or {}).get("throughs") or []
            if thrus:
                t0 = thrus[0]
                self._msg(
                    f"SOLR active — unknown thru est. {float(t0.get('estimated_delay_ps', 0.0)):.1f} ps, "
                    f"S21 {float(t0.get('s21_min_db', 0.0)):.2f}..{float(t0.get('s21_max_db', 0.0)):.2f} dB."
                )

    async def action_toggle_cal(self) -> None:
        if self.app.screen is not self or self.busy:
            return
        enabled = not bool(self._cal_data().get("enabled"))
        await self._run_op("cal_enable", {"enabled": enabled}, f"Calibration {'ON' if enabled else 'OFF'}.")

    async def action_clear_cal(self) -> None:
        if self.app.screen is not self or self.busy:
            return
        await self._run_op("cal_clear", {}, "Cleared calibration and measured standards.")

    def action_save_cal(self) -> None:
        if self.app.screen is not self or self.busy:
            return
        s = (self.report or {}).get("settings") or {}
        cal = self._cal_data()
        info = cal.get("info") or {}
        default_name = default_cal_filename(
            cal.get("type") or "SOLT",
            cal.get("ports") or s.get("excited_ports") or [1, 2],
            info.get("start_hz") if info.get("start_hz") is not None else s.get("start_hz", 0),
            info.get("stop_hz") if info.get("stop_hz") is not None else s.get("stop_hz", 0),
            info.get("points") or s.get("points", 501),
            setup_name=str(cal.get("setup") or ""),
        )

        async def _done(name):
            if name:
                await self._run_op(
                    "cal_save",
                    {"path": name, "replace": True},
                    f"Saved LibreVNA format-3 calibration to {name}.",
                    refresh_files=True,
                )

        self.app.push_screen(
            ValueScreen(
                "Save LibreVNA format-3 .cal file",
                default_name,
                "Name (saved in XDG data calibrations dir) or path ending in .cal (includes setup & params)",
                lambda t: t if t else (_ for _ in ()).throw(ValueError("enter a file name")),
            ),
            _done,
        )

    @on(OptionList.OptionSelected, "#cal-load-list")
    async def on_load_selected(self):
        await self.action_load_selected()

    @on(OptionList.OptionSelected, "#cal-lc-opts")
    async def on_lc_opt_selected(self):
        self._activate_lc_option()

    @on(OptionList.OptionSelected, "#cal-steps")
    async def on_step_selected(self):
        await self.action_measure_selected()

    @on(OptionList.OptionSelected, "#cal-kit-list")
    async def on_kit_selected(self):
        await self._load_selected_calkit()

    @on(Button.Pressed)
    async def on_button(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid.startswith("tab-"):
            self.action_switch_tab(bid.removeprefix("tab-"))
        elif bid == "btn-close":
            self.dismiss(True)
        elif bid == "btn-toggle":
            await self.action_toggle_cal()
        elif bid == "btn-clear":
            await self.action_clear_cal()
        elif bid == "btn-load-sel":
            await self.action_load_selected()
        elif bid == "btn-adopt":
            self.action_toggle_adopt()
        elif bid == "btn-load-path":
            self.action_custom_path()
        elif bid in ("btn-refresh", "btn-refresh-kit", "btn-lc-refresh"):
            await self.action_refresh_lists()
        elif bid == "btn-delete-cal":
            await self.action_delete_selected()
        elif bid == "btn-setup":
            self.action_edit_setup()
        elif bid == "btn-lc-setup":
            self._edit_new_lc_setup()
        elif bid == "btn-lc-grid":
            self.action_sync_lc_grid()
        elif bid == "btn-lc-run":
            await self.action_run_librecal()
        elif bid == "btn-lc-detect":
            await self.action_detect_librecal_ports()
        elif bid == "btn-measure":
            await self.action_measure_selected()
        elif bid == "btn-solt12":
            await self.action_compute("SOLT")
        elif bid == "btn-solr":
            await self.action_compute("SOLR")
        elif bid == "btn-osl1":
            await self.action_compute("OSL1")
        elif bid == "btn-osl2":
            await self.action_compute("OSL2")
        elif bid == "btn-thru":
            await self.action_compute("THRU")
        elif bid == "btn-trl":
            await self.action_compute("TRL")
        elif bid == "btn-save":
            self.action_save_cal()
        elif bid == "btn-load-kit":
            await self._load_selected_calkit()
        elif bid == "btn-kit-path":
            self._prompt_calkit_path()
        elif bid.startswith("demo-"):
            fix = bid.removeprefix("demo-")
            await self._run_op("demo_fixture", {"fixture": fix}, f"Demo fixture switched to {fix.upper()}.")

    def action_close(self):
        self.dismiss(True)


class PresetScreen(ModalScreen):
    """Keyboard-first Preset Manager: apply, save current settings to global config.toml, or delete."""

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True),
        Binding("q", "close", "Close", priority=True),
        Binding("j", "move_cursor(1)", show=False, priority=True),
        Binding("k", "move_cursor(-1)", show=False, priority=True),
        Binding("a", "apply_selected", "Apply", priority=True),
        Binding("s,w", "save_current", "Save", priority=True),
        Binding("d,delete", "delete_selected", "Delete", priority=True),
    ]
    CSS = """
    PresetScreen { align: center middle; background: transparent; }
    #preset-box { width: 88; max-width: 96%; height: auto; max-height: 90%; padding: 0 2; border: round $primary; background: ansi_default; }
    #preset-title { text-style: bold; color: $primary; }
    #preset-cur { margin: 0; color: $text-muted; }
    #preset-list { height: 11; border: solid $panel; background: ansi_default; }
    #preset-btns { height: 1; margin-top: 1; }
    #preset-btns Button { margin-right: 1; min-width: 0; padding: 0; }
    #preset-keys { margin-top: 0; height: auto; }
    #preset-msg { margin-top: 0; color: $primary; height: auto; }
    #preset-msg.err { color: $error; }
    """

    def __init__(self, client, report: dict | None, *, charts: list[str], threshold_db: float):
        super().__init__()
        self.client = client
        self.report = report or {}
        self.current_charts = list(charts)
        self.current_threshold_db = float(threshold_db)
        self.presets: list[dict] = []
        self.busy = False

    def compose(self):
        with Vertical(id="preset-box"):
            yield Static("Presets (saved in global ~/.config/librevnactl/config.toml)", id="preset-title", markup=False)
            yield Static("", id="preset-cur", markup=False)
            yield OptionList(id="preset-list")
            with Horizontal(id="preset-btns"):
                yield Button(Text("[Enter] Apply"), id="btn-pr-apply", variant="primary", compact=True)
                yield Button(Text("[s] Save Current"), id="btn-pr-save", variant="success", compact=True)
                yield Button(Text("[d] Delete"), id="btn-pr-delete", variant="error", compact=True)
                yield Button(Text("[q] Close"), id="btn-pr-close", compact=True)
            yield Static("", id="preset-keys", markup=False)
            yield Static("Loading presets…", id="preset-msg", markup=False)

    async def on_mount(self):
        self._render_summary()
        await self._refresh(quiet=True)
        self.query_one("#preset-list", OptionList).focus()

    def _msg(self, text: str, *, err: bool = False) -> None:
        w = self.query_one("#preset-msg", Static)
        w.update(text)
        w.set_class(err, "err")

    def _render_summary(self) -> None:
        s = (self.report or {}).get("settings") or {}
        cal = (self.report or {}).get("calibration") or {}
        if "start_hz" in s:
            rng = f"{format_frequency(s['start_hz'], unit=True)}–{format_frequency(s['stop_hz'], unit=True)}"
            cal_s = f"CAL {cal.get('type')} {'ON' if cal.get('enabled') else 'OFF'}" if cal.get("active") else "CAL OFF"
            cur = (
                f"Current: {rng} · {s.get('points', 501)}pt · IFBW {format_frequency(s.get('ifbw_hz', 1000), unit=True)} · "
                f"{s.get('power_dbm', -10):g}dBm · {cal_s}"
            )
        else:
            cur = "Current: (waiting for settings)"
        self.query_one("#preset-cur", Static).update(cur)

        bar = Text()
        for k, desc in (("↑↓/jk", "select"), ("Enter/a", "apply"), ("s", "save current"), ("d", "delete"), ("Esc/q", "close")):
            bar.append(k, style=f"bold {AMBER}")
            bar.append(f" {desc}  ", style="dim")
        self.query_one("#preset-keys", Static).update(bar)

    def _render_list(self, select_name: str | None = None) -> None:
        ol = self.query_one("#preset-list", OptionList)
        prev = ol.highlighted
        active = ((self.report or {}).get("settings") or {}).get("preset")
        ol.clear_options()
        target_idx = None
        for idx, p in enumerate(self.presets):
            name = p["name"]
            if select_name and name == select_name:
                target_idx = idx
            elif target_idx is None and prev is None and active and name == active:
                target_idx = idx
            star = "★" if (active and name == active) else " "
            tag = "cfg" if not p.get("builtin") else "bin"
            sw = p.get("sweep") or {}
            rng = (
                f"{format_frequency(sw['start_hz'])}–{format_frequency(sw['stop_hz'])}"
                if sw.get("start_hz") is not None and sw.get("stop_hz") is not None
                else ""
            )
            pts = f"{sw['points']}pt" if sw.get("points") else ""
            desc = (p.get("description") or "")[:30]
            line = f"{star} {name[:18]:18s} [{tag:3s}] {rng:15s} {pts:6s} {desc}"
            ol.add_option(Option(Text(line), id=str(idx)))
        if self.presets:
            hl = target_idx if target_idx is not None else (prev or 0)
            ol.highlighted = max(0, min(len(self.presets) - 1, hl))

    async def _refresh(self, *, select_name: str | None = None, quiet: bool = False) -> None:
        try:
            res = await asyncio.to_thread(self.client.request, "presets", {})
            self.presets = res.get("presets") or []
            self._render_list(select_name=select_name)
            if not quiet:
                self._msg(f"Loaded {len(self.presets)} presets.")
            else:
                self._msg("Press Enter to apply, [s] to save current settings to config.toml, [d] to delete.")
        except Exception as exc:
            err = control_error(exc)
            self._msg(f"{err.code}: {err.message}", err=True)

    def action_move_cursor(self, delta: int) -> None:
        if self.app.screen is not self:
            return
        ol = self.query_one("#preset-list", OptionList)
        if delta > 0:
            ol.action_cursor_down()
        else:
            ol.action_cursor_up()

    async def action_apply_selected(self) -> None:
        if self.app.screen is not self or self.busy or not self.presets:
            return
        hl = self.query_one("#preset-list", OptionList).highlighted
        if hl is None or not (0 <= hl < len(self.presets)):
            return
        name = self.presets[hl]["name"]
        self.busy = True
        self._msg(f"Applying preset {name}…")
        try:
            rep = await asyncio.to_thread(self.client.request, "preset_apply", {"name": name})
            self.dismiss({"applied": name, "report": rep})
        except Exception as exc:
            err = control_error(exc)
            self._msg(f"{err.code}: {err.message}", err=True)
        finally:
            self.busy = False

    def action_save_current(self) -> None:
        if self.app.screen is not self or self.busy:
            return
        s = (self.report or {}).get("settings") or {}
        if s.get("preset"):
            default_name = str(s["preset"])
        elif "start_hz" in s:
            f0 = format_frequency(s["start_hz"], 2).replace(".", "_")
            f1 = format_frequency(s["stop_hz"], 2).replace(".", "_")
            default_name = f"band_{f0}-{f1}"
        else:
            default_name = "my-preset"

        async def _done(name):
            if not name:
                return
            self.busy = True
            self._msg(f"Saving preset {name} to config.toml…")
            try:
                res = await asyncio.to_thread(
                    self.client.request,
                    "preset_save",
                    {
                        "name": name,
                        "replace": True,
                        "view": {"charts": self.current_charts, "threshold_db": self.current_threshold_db},
                    },
                )
                self.report = await asyncio.to_thread(self.client.request, "describe", {})
                self._render_summary()
                await self._refresh(select_name=name, quiet=True)
                dest = res.get("saved_to") or "config.toml"
                self._msg(f"Saved preset {name!r} to {dest}.")
            except Exception as exc:
                err = control_error(exc)
                self._msg(f"{err.code}: {err.message}", err=True)
            finally:
                self.busy = False

        self.app.push_screen(
            ValueScreen(
                "Save Current Settings as Preset",
                default_name,
                "Stored under [presets.<name>] in ~/.config/librevnactl/config.toml (letters, digits, '.', '_', '-').",
                lambda t: t if t else (_ for _ in ()).throw(ValueError("enter a preset name")),
            ),
            _done,
        )

    async def action_delete_selected(self) -> None:
        if self.app.screen is not self or self.busy or not self.presets:
            return
        hl = self.query_one("#preset-list", OptionList).highlighted
        if hl is None or not (0 <= hl < len(self.presets)):
            return
        p = self.presets[hl]
        if p.get("builtin"):
            self._msg(f"{p['name']!r} is a built-in preset and cannot be deleted.", err=True)
            return
        self.busy = True
        try:
            await asyncio.to_thread(self.client.request, "preset_delete", {"name": p["name"]})
            await self._refresh(quiet=True)
            self._msg(f"Deleted preset {p['name']!r} from config.toml.")
        except Exception as exc:
            err = control_error(exc)
            self._msg(f"{err.code}: {err.message}", err=True)
        finally:
            self.busy = False

    @on(OptionList.OptionSelected, "#preset-list")
    async def on_preset_chosen(self):
        await self.action_apply_selected()

    @on(Button.Pressed)
    async def on_button(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid == "btn-pr-apply":
            await self.action_apply_selected()
        elif bid == "btn-pr-save":
            self.action_save_current()
        elif bid == "btn-pr-delete":
            await self.action_delete_selected()
        elif bid == "btn-pr-close":
            self.dismiss(None)

    def action_close(self):
        self.dismiss(None)


class MarkerScreen(ModalScreen):
    """Keyboard-first Marker Setup (M1–M4): set exact freq, jump to best/peak, center, delete, clear."""

    BINDINGS = [
        Binding("escape", "close", "Close", priority=True),
        Binding("q", "close", "Close", priority=True),
        Binding("j", "move_cursor(1)", show=False, priority=True),
        Binding("k", "move_cursor(-1)", show=False, priority=True),
        Binding("1", "select_marker(1)", show=False, priority=True),
        Binding("2", "select_marker(2)", show=False, priority=True),
        Binding("3", "select_marker(3)", show=False, priority=True),
        Binding("4", "select_marker(4)", show=False, priority=True),
        Binding("e", "edit_selected", "Set Freq", priority=True),
        Binding("m", "jump_best", "Best S11", priority=True),
        Binding("n", "jump_peak", "Peak S21", priority=True),
        Binding("c", "center_selected", "Center", priority=True),
        Binding("d,x,delete", "delete_selected", "Delete", priority=True),
        Binding("X", "clear_all", "Clear All", priority=True),
    ]
    CSS = """
    MarkerScreen { align: center middle; background: transparent; }
    #mkr-box { width: 90; max-width: 96%; height: auto; max-height: 90%; padding: 0 2; border: round $primary; background: ansi_default; }
    #mkr-title { text-style: bold; color: $primary; }
    #mkr-delta { margin: 0; color: $text-muted; height: auto; }
    #mkr-list { height: 6; border: solid $panel; background: ansi_default; }
    #mkr-btns { height: 1; margin-top: 1; }
    #mkr-btns Button { margin-right: 1; min-width: 0; padding: 0; }
    #mkr-global-row { height: 1; margin-top: 1; }
    #mkr-global-row Button { margin-right: 1; min-width: 0; padding: 0; }
    #mkr-keys { margin-top: 0; height: auto; }
    #mkr-msg { margin-top: 0; color: $primary; height: auto; }
    #mkr-msg.err { color: $error; }
    """

    def __init__(self, app_ref: "LibreVNAApp"):
        super().__init__()
        self.vna = app_ref

    def compose(self):
        with Vertical(id="mkr-box"):
            yield Static("Marker Setup (synchronized M1–M4 · Shift+1–4 sets frequency directly)", id="mkr-title", markup=False)
            yield Static("", id="mkr-delta", markup=False)
            yield OptionList(id="mkr-list")
            with Horizontal(id="mkr-btns"):
                yield Button(Text("[Enter] Freq"), id="btn-mk-edit", variant="primary", compact=True)
                yield Button(Text("[m] Best S11"), id="btn-mk-best", compact=True)
                yield Button(Text("[n] Peak S21"), id="btn-mk-peak", compact=True)
                yield Button(Text("[c] Center"), id="btn-mk-center", compact=True)
            with Horizontal(id="mkr-global-row"):
                yield Button(Text("[d] Delete"), id="btn-mk-del", variant="error", compact=True)
                yield Button(Text("[X] Clear All"), id="btn-mk-clear", variant="error", compact=True)
                yield Button(Text("[q] Close"), id="btn-mk-close", compact=True)
            yield Static("", id="mkr-keys", markup=False)
            yield Static("Select M1–M4 and press Enter to type frequency (k/M/G tiles), or m/n to track extrema.", id="mkr-msg", markup=False)

    def on_mount(self):
        self._refresh_list(select_id=self.vna.active_marker_id)
        bar = Text()
        for k, desc in (
            ("1–4/↑↓", "select"),
            ("Enter/e", "set freq"),
            ("m/n", "best S11/peak S21"),
            ("c", "center"),
            ("d/x", "del"),
            ("X", "clear"),
            ("Esc", "close"),
        ):
            bar.append(k, style=f"bold {AMBER}")
            bar.append(f" {desc}  ", style="dim")
        self.query_one("#mkr-keys", Static).update(bar)
        self.query_one("#mkr-list", OptionList).focus()

    def _selected_id(self) -> int:
        hl = self.query_one("#mkr-list", OptionList).highlighted
        return (hl + 1) if (hl is not None and 0 <= hl < 4) else self.vna.active_marker_id

    def _msg(self, text: str, *, err: bool = False) -> None:
        w = self.query_one("#mkr-msg", Static)
        w.update(text)
        w.set_class(err, "err")

    def _refresh_list(self, *, select_id: int | None = None) -> None:
        ol = self.query_one("#mkr-list", OptionList)
        prev = ol.highlighted
        by_id = {int(m["id"]): m for m in self.vna.markers}
        ev_by_id = {int(m["id"]): pv for m, pv in self.vna._evaluated_markers()}
        ol.clear_options()
        for mid in (1, 2, 3, 4):
            ptr = "▸" if mid == self.vna.active_marker_id else " "
            m = by_id.get(mid)
            pv = ev_by_id.get(mid)
            row = Text()
            row.append(f"{ptr} M{mid}  ", style=render.marker_style(mid))
            if pv is not None:
                swr_s = ">99.9" if pv["swr"] >= 100.0 else f"{pv['swr']:5.2f}"
                r_v = max(-999.0, min(999.0, pv["r_ohm"]))
                x_v = max(-999.0, min(999.0, pv["x_ohm"]))
                row.append(f"{format_frequency_fixed(pv['frequency_hz'], 4, unit=True)}  ", style="bold")
                row.append(f"S11 {pv['s11_db']:+7.2f} dB  ", style=TEAL)
                row.append(f"SWR {swr_s}  ", style="bold")
                row.append(f"S21 {pv['s21_db']:+7.2f} dB  ", style=AMBER)
                row.append(f"Z {r_v:5.1f}{x_v:+6.1f}jΩ", style="dim")
            elif m is not None:
                row.append(f"{format_frequency(m['frequency_hz'], 4, unit=True)}  (outside current sweep span)", style="dim")
            else:
                row.append("(off — press Enter to set frequency, or m/n)", style="dim")
            ol.add_option(Option(row, id=str(mid)))
        target = (select_id - 1) if select_id in (1, 2, 3, 4) else (prev or 0)
        ol.highlighted = max(0, min(3, target))

        delta_w = self.query_one("#mkr-delta", Static)
        if 1 in ev_by_id and 2 in ev_by_id:
            p1, p2 = ev_by_id[1], ev_by_id[2]
            df = p2["frequency_hz"] - p1["frequency_hz"]
            ds11 = p2["s11_db"] - p1["s11_db"]
            ds21 = p2["s21_db"] - p1["s21_db"]
            sign = "+" if df >= 0 else "-"
            dt = Text()
            dt.append("Δ(M2−M1):  ", style=f"bold {AMBER}")
            dt.append(f"{sign}{format_frequency(abs(df), 4, unit=True)}   ", style="bold")
            dt.append(f"ΔS11 {ds11:+6.2f} dB   ", style=TEAL)
            dt.append(f"ΔS21 {ds21:+6.2f} dB", style=AMBER)
            delta_w.update(dt)
        else:
            delta_w.update("Tip: place both M1 and M2 to display Δ(M2−M1). All markers sync live with the Web UI.")

    def action_move_cursor(self, delta: int) -> None:
        if self.app.screen is not self:
            return
        ol = self.query_one("#mkr-list", OptionList)
        if delta > 0:
            ol.action_cursor_down()
        else:
            ol.action_cursor_up()
        self.vna.active_marker_id = self._selected_id()
        self.vna._sync_marker_index_from_markers()
        self.vna.dirty = True

    def action_select_marker(self, marker_id: int) -> None:
        if self.app.screen is not self:
            return
        self.vna.active_marker_id = int(marker_id)
        self.vna._sync_marker_index_from_markers()
        self._refresh_list(select_id=marker_id)
        self.vna.dirty = True
        self._msg(f"Selected M{marker_id}.")

    def action_edit_selected(self) -> None:
        if self.app.screen is not self:
            return
        mid = self._selected_id()
        self.vna.active_marker_id = mid

        def _after(_val):
            self._refresh_list(select_id=mid)
            self._msg(f"Updated M{mid}.")

        self.vna.open_marker_value_prompt(mid, on_done=_after)

    def action_jump_best(self) -> None:
        if self.app.screen is not self or self.vna.live_f is None or self.vna.live_s11 is None:
            return
        mid = self._selected_id()
        best = self.vna._safe_extrema(mathlib.db(self.vna.live_s11), maximum=False)
        if best is None:
            return
        self.vna.active_marker_id = mid
        self.vna._set_active_marker_index(best, immediate=True)
        self.vna._save_display()
        self._refresh_list(select_id=mid)
        self._msg(f"Moved M{mid} to best S11 @ {format_frequency(float(self.vna.live_f[best]), 4, unit=True)}.")

    def action_jump_peak(self) -> None:
        if self.app.screen is not self or self.vna.live_f is None or self.vna.live_s21 is None:
            return
        mid = self._selected_id()
        peak = self.vna._safe_extrema(mathlib.db(self.vna.live_s21), maximum=True)
        if peak is None:
            return
        self.vna.active_marker_id = mid
        self.vna._set_active_marker_index(peak, immediate=True)
        self.vna._save_display()
        self._refresh_list(select_id=mid)
        self._msg(f"Moved M{mid} to peak S21 @ {format_frequency(float(self.vna.live_f[peak]), 4, unit=True)}.")

    async def action_center_selected(self) -> None:
        if self.app.screen is not self:
            return
        mid = self._selected_id()
        mk = next((m for m in self.vna.markers if int(m["id"]) == mid), None)
        if mk is None:
            self._msg(f"M{mid} is not placed yet.", err=True)
            return
        freq = float(mk["frequency_hz"])
        self.dismiss(None)
        await self.vna.issue("configure", {"center": round(freq)}, success=f"Centered on M{mid} ({format_frequency(freq, unit=True)}).")

    def action_delete_selected(self) -> None:
        if self.app.screen is not self:
            return
        mid = self._selected_id()
        self.vna.remove_marker(mid)
        self._refresh_list(select_id=mid)
        self._msg(f"Removed M{mid}.")

    def action_clear_all(self) -> None:
        if self.app.screen is not self:
            return
        self.vna.clear_all_markers()
        self._refresh_list(select_id=1)
        self._msg("Cleared all markers.")

    @on(OptionList.OptionHighlighted, "#mkr-list")
    def on_list_highlighted(self, event: OptionList.OptionHighlighted):
        if event.option_id and event.option_id.isdigit():
            self.vna.active_marker_id = int(event.option_id)
            self.vna._sync_marker_index_from_markers()
            self.vna.dirty = True

    @on(OptionList.OptionSelected, "#mkr-list")
    def on_list_selected(self):
        self.action_edit_selected()

    @on(Button.Pressed)
    async def on_button(self, event: Button.Pressed):
        bid = event.button.id or ""
        if bid == "btn-mk-edit":
            self.action_edit_selected()
        elif bid == "btn-mk-best":
            self.action_jump_best()
        elif bid == "btn-mk-peak":
            self.action_jump_peak()
        elif bid == "btn-mk-center":
            await self.action_center_selected()
        elif bid == "btn-mk-del":
            self.action_delete_selected()
        elif bid == "btn-mk-clear":
            self.action_clear_all()
        elif bid == "btn-mk-close":
            self.dismiss(None)

    def action_close(self):
        self.dismiss(None)


HELP_TEXT = """[b]librevnactl · keyboard controls[/b]

[b]Sweep & Regime[/b]                       [b]Charts & Display[/b]
Space   pause / resume sweeping          1–9   toggle charts (0 = default S11 + S21)
f / w   center / span (k/M/G tiles)            1 Smith  2 S11  3 SWR  4 S21  5 S22
a / z   start / stop (k/M/G tiles)             6 S12  7 Imp(R/X)  8 Delay  9 TDR
+ / -   zoom in / out around marker      F     toggle live per-chart Auto-Fit
h / l   pan left / right 10 %            A     fit & lock every chart to trace
r / t   IF bandwidth / power (dBm)       [ / ] reference dB level −/+ 10 dB
p / g   points / complex averaging       { / } vertical dB range −/+ 10 dB
u       cycle excited ports (1,2/1/2)    V     reset to fixed +10..−70 dB scale
P       presets (apply / save / delete)  H / c peak-hold overlay on/off / clear
                                         ← / → move active marker (Shift: ×10)
                                         m / n jump marker to best S11 / peak S21
                                         M     Marker Setup (M1–M4 synced w/ Web)
                                         Shift+1–4 (!@#$) set M1–M4 freq directly
                                         x / X delete active marker / clear all
                                         Enter center sweep on active marker

[b]Calibration, De-embedding & Sharing[/b]
K       open Calibration Manager (tabs: 1 Load · 2 Calibrate · 3 Save & Kit)
C       toggle active calibration ON / OFF
D       port extension & system impedance Z0
N       set DUT name (used in Touchstone .s2p filenames & headers)
s       store live trace to shared memory
e / R   export .s2p Touchstone / toggle JSONL recording
L / T   lock or unlock control / take control
o / O   show Web UI link / open Web UI in browser   ? / q help / quit

[dim]Escape to return[/dim]"""


class HelpScreen(ModalScreen):
    BINDINGS = [("escape", "close", "Close"), ("question_mark", "close", "Close"), ("q", "close", "Close")]
    CSS = """
    HelpScreen { align: center middle; background: transparent; }
    #help { width: 88; max-width: 96%; height: auto; padding: 1 2; border: round $primary; background: ansi_default; }
    """

    def compose(self):
        yield Static(HELP_TEXT, id="help")

    def action_close(self):
        self.dismiss()


class LibreVNAApp(App):
    TITLE = "librevnactl"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("space", "toggle_acquire", "Pause"),
        Binding("f", "edit('center')", "Center"),
        Binding("w", "edit('span')", "Span"),
        Binding("a", "edit('start')", "Start", show=False),
        Binding("z", "edit('stop')", "Stop", show=False),
        Binding("r", "edit('ifbw')", "IFBW"),
        Binding("t", "edit('power_dbm')", "Power"),
        Binding("p", "edit('points')", "Pts", show=False),
        Binding("g", "edit('averaging')", "Avg", show=False),
        Binding("u", "cycle_ports", "Ports", show=False),
        Binding("K", "calibration", "Cal"),
        Binding("C", "toggle_cal", "CalOn", show=False),
        Binding("D", "deembed", "Deemb", show=False),
        Binding("P", "preset", "Preset"),
        Binding("1", "toggle_chart('smith')", "Charts", key_display="1–9"),
        *[Binding(k, f"toggle_chart('{name}')", show=False) for k, (name, _) in list(CHARTS.items())[1:]],
        Binding("0", "default_charts", show=False),
        Binding("plus,equals_sign", "zoom(0.5)", show=False),
        Binding("minus", "zoom(2.0)", show=False),
        Binding("h", "pan(-0.1)", show=False),
        Binding("l", "pan(0.1)", show=False),
        Binding("left", "marker(-1)", show=False),
        Binding("right", "marker(1)", show=False),
        Binding("shift+left", "marker(-10)", show=False),
        Binding("shift+right", "marker(10)", show=False),
        Binding("m", "jump_best", "Best"),
        Binding("n", "jump_s21", show=False),
        Binding(ENTER_KEYS, "center_marker", show=False),
        Binding("left_square_bracket", "ref(-10)", show=False),
        Binding("right_square_bracket", "ref(10)", show=False),
        Binding("left_curly_bracket", "scale(-10)", show=False),
        Binding("right_curly_bracket", "scale(10)", show=False),
        Binding("A", "autoscale", "Fit"),
        Binding("F", "toggle_autofit", "Auto"),
        Binding("V", "reset_scale", show=False),
        Binding("H", "toggle_hold", show=False),
        Binding("c", "clear_hold", show=False),
        Binding("M", "markers_setup", "Mkr"),
        Binding("exclamation_mark", "edit_marker(1)", show=False),
        Binding("at", "edit_marker(2)", show=False),
        Binding("number_sign", "edit_marker(3)", show=False),
        Binding("dollar_sign", "edit_marker(4)", show=False),
        Binding("x", "delete_marker", show=False),
        Binding("X", "clear_markers", show=False),
        Binding("N", "edit_dut", "DUT", show=False),
        Binding("s", "store_memory", show=False),
        Binding("e", "export_s2p", "Export"),
        Binding("R", "toggle_record", "Rec"),
        Binding("L", "toggle_lock", show=False),
        Binding("T", "take_control", show=False),
        Binding("o", "show_web", "Web"),
        Binding("O", "open_web", show=False),
        Binding("question_mark", "help", "Help"),
        Binding("q", "quit", "Quit"),
        Binding("ctrl+c", "quit", "Quit", show=False, priority=True),
    ]
    CSS = """
    Screen { background: $background; color: $foreground; }
    #masthead { height: 1; padding: 0 1; }
    #settings { height: 1; padding: 0 1; }
    #chartbar { height: 1; padding: 0 1; }
    #body { height: 1fr; }
    #smith-col { width: 42%; max-width: 56; height: 1fr; display: none; }
    #markers-panel { height: auto; max-height: 10; padding: 0 1; border-top: solid $panel; display: none; }
    #xy-area { width: 1fr; height: 1fr; }
    .xy-row { height: 1fr; }
    #markers-strip { height: auto; max-height: 3; padding: 0 1; display: none; }
    #readout { height: 1; padding: 0 1; }
    #notice { height: auto; max-height: 2; padding: 0 1; color: $primary; }
    #notice.failed { color: $error; }
    Footer { background: $panel; }
    """

    def __init__(
        self,
        client,
        *,
        app_config: AppConfig | None = None,
        session: SessionStore | None = None,
        demo: bool = False,
        owns_service: bool = False,
        web_link: str | None = None,
        save_dir: Path = Path("captures"),
    ):
        super().__init__(ansi_color=True)
        self.client = client
        self.app_config = app_config or AppConfig()
        self.session = session or SessionStore(enabled=False)
        self.demo = demo
        self.owns_service = owns_service
        self.web_link = web_link
        self.save_dir = save_dir

        self.charts: list[str] = list(self.app_config.display.charts or DEFAULT_CHARTS)
        self.ref_db: float = self.app_config.display.ref_db
        self.range_db: float = self.app_config.display.range_db
        self.auto_fit: bool = self.app_config.display.auto_fit
        self.chart_ranges: dict[str, tuple[float, float]] = {}
        self.threshold_db: float = self.app_config.display.threshold_db
        self.hold_enabled: bool = self.app_config.display.peak_hold
        self._restored_marker_freq_hz: float | None = None
        self._has_saved_charts = False
        self._has_saved_threshold = False
        self._display_dirty = False

        should_restore_display = bool(
            self.session.enabled
            and self.app_config.persist_state
            and self.app_config.restore_state
            and not self.app_config.explicit_config
            and not self.app_config.explicit_preset
        )
        if should_restore_display:
            saved_disp = self.session.load().get("display")
            if isinstance(saved_disp, dict):
                self._restore_display(saved_disp)

        self.hold_s11_db: np.ndarray | None = None
        self.hold_s21_db: np.ndarray | None = None
        self.hold_key: tuple | None = None

        self.report: dict | None = None
        self.sweep: dict | None = None
        self.live_grid: tuple[float, float, int] | None = None
        self.live_f: np.ndarray | None = None
        self.live_s11: np.ndarray | None = None
        self.live_s21: np.ndarray | None = None
        self.live_s12: np.ndarray | None = None
        self.live_s22: np.ndarray | None = None
        self.live_z0: float = 50.0
        self.live_last_t: float = 0.0
        self.scan_hz: float | None = None
        self.scan_index: int | None = None
        self.marker_index: int | None = None
        self.markers: list[dict] = []
        self.active_marker_id: int = 1
        self._marker_sync_pending: bool = False
        self._marker_sync_timer = None
        self.pending = False
        self.subscription_failed = False
        self.shown_error: str | None = None
        self.dirty = True
        self.last_draw = 0.0
        self.record_file = None
        self.record_count = 0
        self.lock_token: str | None = None
        self._preset_seen = ...

        self.register_theme(Theme(
            name="librevna",
            ansi=True,
            primary=AMBER,
            secondary=TEAL,
            foreground="ansi_default",
            background="ansi_default",
            surface="ansi_default",
            panel="ansi_default",
            success=TEAL,
            warning=AMBER,
            error=ROSE,
            dark=True,
            variables={
                "ansi-background": "ansi_default",
                "ansi-foreground": "ansi_default",
                "footer-key-foreground": AMBER,
                "scrollbar-background": "ansi_default",
                "scrollbar-background-hover": "ansi_default",
                "scrollbar-background-active": "ansi_default",
            },
        ))
        self.theme = "librevna"

    def compose(self):
        yield Static("librevnactl — connecting to device owner…", id="masthead", markup=False)
        yield Static("", id="settings", markup=False)
        yield Static("", id="chartbar", markup=False)
        with Horizontal(id="body"):
            with Vertical(id="smith-col"):
                yield ChartWidget(id="chart-smith")
                yield Static("", id="markers-panel", markup=False)
            with Vertical(id="xy-area"):
                with Horizontal(id="xy-row-0", classes="xy-row"):
                    yield ChartWidget(id="xy-slot-0")
                    yield ChartWidget(id="xy-slot-1")
                with Horizontal(id="xy-row-1", classes="xy-row"):
                    yield ChartWidget(id="xy-slot-2")
                    yield ChartWidget(id="xy-slot-3")
        yield Static("", id="markers-strip", markup=False)
        yield Static("", id="readout", markup=False)
        yield Static("? help · K calibration wizard · 1–9 charts", id="notice", markup=False)
        yield Footer()

    def on_mount(self):
        self._sync_layout()
        self.follow_events()
        self.set_interval(1 / 20, self.tick)

    @work(thread=True, exclusive=True, group="events")
    def follow_events(self):
        worker = get_current_worker()
        try:
            for ev in self.client.events(("state", "sweep", "progress"), client="tui"):
                if worker.is_cancelled:
                    break
                kind = ev.get("event")
                if kind in ("state", "ready"):
                    self.post_message(StateChanged(ev["data"]))
                    if ev["data"]["connection"]["state"] == "stopped":
                        break
                elif kind == "progress":
                    self.post_message(SweepProgress(ev["data"]))
                elif kind == "sweep":
                    self.post_message(SweepArrived(ev["data"]))
        except Exception as exc:
            if not worker.is_cancelled:
                self.post_message(StreamFailed(control_error(exc)))

    def _restore_display(self, saved: dict) -> None:
        raw_charts = saved.get("charts")
        if isinstance(raw_charts, list):
            valid = [c for c in raw_charts if c in CHART_ORDER]
            if valid:
                self.charts = valid
                self._has_saved_charts = True
        if type(saved.get("auto_fit")) is bool:
            self.auto_fit = saved["auto_fit"]
        raw_ranges = saved.get("chart_ranges")
        if isinstance(raw_ranges, dict) and not self.auto_fit:
            for k, pair in raw_ranges.items():
                if (
                    k in CHART_ORDER
                    and isinstance(pair, (list, tuple))
                    and len(pair) == 2
                    and all(isinstance(v, (int, float)) and np.isfinite(v) for v in pair)
                    and float(pair[0]) < float(pair[1])
                ):
                    self.chart_ranges[k] = (float(pair[0]), float(pair[1]))
        if isinstance(saved.get("ref_db"), (int, float)) and np.isfinite(saved["ref_db"]):
            self.ref_db = float(saved["ref_db"])
        if isinstance(saved.get("range_db"), (int, float)) and np.isfinite(saved["range_db"]) and saved["range_db"] > 0:
            self.range_db = float(saved["range_db"])
        if isinstance(saved.get("threshold_db"), (int, float)) and np.isfinite(saved["threshold_db"]):
            self.threshold_db = float(saved["threshold_db"])
            self._has_saved_threshold = True
        if type(saved.get("hold_enabled")) is bool:
            self.hold_enabled = saved["hold_enabled"]
        mf = saved.get("marker_freq_hz")
        if isinstance(mf, (int, float)) and np.isfinite(mf) and mf >= 0:
            self._restored_marker_freq_hz = float(mf)

    def _save_display(self) -> None:
        if not self.session.enabled:
            return
        marker_freq: float | None = None
        if self.sweep and self.marker_index is not None:
            freqs = self.sweep.get("frequencies_hz") or []
            if 0 <= self.marker_index < len(freqs):
                marker_freq = float(freqs[self.marker_index])
        elif self._restored_marker_freq_hz is not None:
            marker_freq = self._restored_marker_freq_hz
        ranges_snap = (
            {}
            if self.auto_fit
            else {k: [float(lo), float(hi)] for k, (lo, hi) in self.chart_ranges.items()}
        )
        self.session.save_sections(
            display={
                "charts": list(self.charts),
                "auto_fit": bool(self.auto_fit),
                "chart_ranges": ranges_snap,
                "ref_db": float(self.ref_db),
                "range_db": float(self.range_db),
                "threshold_db": float(self.threshold_db),
                "hold_enabled": bool(self.hold_enabled),
                "marker_freq_hz": marker_freq,
            }
        )
        self._display_dirty = False

    def _sync_marker_index_from_markers(self) -> None:
        if not self.markers:
            self.marker_index = None
            return
        active = next((m for m in self.markers if int(m["id"]) == self.active_marker_id), None)
        if active is None:
            active = self.markers[0]
            self.active_marker_id = int(active["id"])
        if self.live_f is None or not len(self.live_f):
            return
        f = self.live_f
        mf = float(active["frequency_hz"])
        if f[0] <= mf <= f[-1]:
            self.marker_index = int(np.argmin(np.abs(f - mf)))
        else:
            self.marker_index = None

    def _schedule_marker_sync(self, delay: float = 0.06) -> None:
        self._marker_sync_pending = True
        if self._marker_sync_timer is not None:
            self._marker_sync_timer.stop()
        self._marker_sync_timer = self.set_timer(delay, self._push_markers_now)

    def _marker_payload(self) -> list[dict]:
        return [
            {
                "id": int(m["id"]),
                "frequency_hz": float(m["frequency_hz"]),
                **({"label": m["label"]} if m.get("label") else {}),
            }
            for m in self.markers
        ]

    def _push_markers_now(self) -> None:
        if self._marker_sync_timer is not None:
            self._marker_sync_timer.stop()
            self._marker_sync_timer = None
        self._marker_sync_pending = True
        self._send_markers(self._marker_payload())

    @work(exclusive=True, group="markers")
    async def _send_markers(self, payload: list[dict]) -> None:
        try:
            if not self.subscription_failed:
                await asyncio.to_thread(self.client.request, "markers", {"markers": payload})
        except Exception as exc:
            err = control_error(exc)
            self.notice(f"markers: {err.message}", failed=True)
        finally:
            self._marker_sync_pending = False

    def _set_active_marker_index(self, idx: int, *, immediate: bool = False) -> None:
        if self.live_f is None or not len(self.live_f):
            return
        idx = max(0, min(len(self.live_f) - 1, int(idx)))
        freq = float(self.live_f[idx])
        self.marker_index = idx
        mid = self.active_marker_id
        existing = next((m for m in self.markers if int(m["id"]) == mid), None)
        lbl = (existing or {}).get("label") or f"M{mid}"
        updated = [m for m in self.markers if int(m["id"]) != mid]
        updated.append({"id": mid, "frequency_hz": freq, "label": lbl})
        self.markers = sorted(updated, key=lambda m: int(m["id"]))
        self._display_dirty = True
        self.dirty = True
        if immediate:
            self._push_markers_now()
        else:
            self._schedule_marker_sync()

    def on_state_changed(self, msg: StateChanged) -> None:
        self.report = msg.report
        if not self._marker_sync_pending:
            remote_markers = list(self.report.get("markers") or [])
            self.markers = sorted(remote_markers, key=lambda m: int(m["id"]))
            self._sync_marker_index_from_markers()
        settings = self.report.get("settings") or {}
        if settings.get("preset") != self._preset_seen:
            first = self._preset_seen is ...
            self._preset_seen = settings.get("preset")
            view = settings.get("view") or {}
            apply_charts = bool(view.get("charts")) and (
                not first
                or self.app_config.explicit_preset
                or (
                    not self._has_saved_charts
                    and not self.app_config.display.charts_explicit
                    and bool(settings.get("preset"))
                )
            )
            if apply_charts:
                valid = [c for c in view["charts"] if c in CHART_ORDER]
                if valid:
                    self.charts = valid
                    self._sync_layout()
            apply_thresh = view.get("threshold_db") is not None and (
                not first
                or self.app_config.explicit_preset
                or (not self._has_saved_threshold and not self.app_config.display.threshold_explicit)
            )
            if apply_thresh:
                self.threshold_db = float(view["threshold_db"])
            if not first and (apply_charts or apply_thresh):
                self._save_display()
        self.dirty = True
        if self.report["connection"]["state"] == "stopped":
            self.exit()

    def on_sweep_progress(self, msg: SweepProgress) -> None:
        p = msg.progress
        n = int(p["points"])
        grid_key = (float(p["start_hz"]), float(p["stop_hz"]), n)
        if self.live_grid != grid_key or self.live_f is None or len(self.live_f) != n:
            if p.get("log_sweep"):
                self.live_f = np.geomspace(max(1.0, grid_key[0]), grid_key[1], n)
            else:
                self.live_f = np.linspace(grid_key[0], grid_key[1], n)
            nan_c = np.full(n, np.nan + 1j * np.nan, dtype=np.complex128)
            self.live_s11 = nan_c.copy()
            self.live_s21 = nan_c.copy()
            self.live_s12 = nan_c.copy()
            self.live_s22 = nan_c.copy()
            if self.live_grid is not None:
                self.marker_index = None
                self.hold_key = None
            self.live_grid = grid_key

        off = int(p["offset"])
        cf = np.asarray(p["frequencies_hz"], dtype=float)
        end = min(n, off + len(cf))
        k = end - off
        if k > 0:
            assert self.live_s11 is not None and self.live_s21 is not None
            assert self.live_s12 is not None and self.live_s22 is not None
            self.live_f[off:end] = cf[:k]
            self.live_s11[off:end] = mathlib.as_complex(p["s11"])[:k]
            self.live_s21[off:end] = mathlib.as_complex(p["s21"])[:k]
            self.live_s12[off:end] = mathlib.as_complex(p["s12"])[:k]
            self.live_s22[off:end] = mathlib.as_complex(p["s22"])[:k]
        self.live_z0 = float(p.get("z0_ohm", 50.0))
        self.live_last_t = float(p.get("sample_monotonic") or time.monotonic())
        self.scan_index = int(p["cursor_index"])
        self.scan_hz = float(p["cursor_hz"])
        self.dirty = True

    def on_sweep_arrived(self, msg: SweepArrived) -> None:
        sw = msg.sweep
        prev = self.sweep
        self.sweep = sw
        f = np.asarray(sw["frequencies_hz"], dtype=float)
        s11 = mathlib.as_complex(sw["s11"])
        s21 = mathlib.as_complex(sw["s21"])
        s12 = mathlib.as_complex(sw["s12"])
        s22 = mathlib.as_complex(sw["s22"])
        grid_key = (float(sw["start_hz"]), float(sw["stop_hz"]), int(sw["points"]))
        if prev and (float(prev["start_hz"]), float(prev["stop_hz"]), int(prev["points"])) != grid_key:
            self.marker_index = None
            self.hold_key = None
        self.live_grid = grid_key
        self.live_f = f
        self.live_s11 = s11
        self.live_s21 = s21
        self.live_s12 = s12
        self.live_s22 = s22
        self.live_z0 = float(sw.get("z0_ohm", 50.0))
        self.live_last_t = float(sw["sample_monotonic"])
        self.scan_index = len(f) - 1 if len(f) else None
        self.scan_hz = float(f[-1]) if len(f) else None

        if self.markers:
            self._sync_marker_index_from_markers()
            self._restored_marker_freq_hz = None
        elif self.marker_index is None and self._restored_marker_freq_hz is not None:
            if len(f) and f[0] <= self._restored_marker_freq_hz <= f[-1]:
                self.marker_index = int(np.argmin(np.abs(f - self._restored_marker_freq_hz)))
            self._restored_marker_freq_hz = None
        s11_db = mathlib.db(s11)
        s21_db = mathlib.db(s21)
        if self.hold_key != grid_key or self.hold_s11_db is None:
            self.hold_key = grid_key
            self.hold_s11_db = s11_db.copy()
            self.hold_s21_db = s21_db.copy()
        else:
            self.hold_s11_db = np.minimum(self.hold_s11_db, s11_db)  # deepest match hold for S11
            self.hold_s21_db = np.maximum(self.hold_s21_db, s21_db)  # peak transmission hold for S21
        if self.record_file is not None:
            try:
                self.record_file.write(json.dumps(sw, allow_nan=False) + "\n")
                self.record_file.flush()
                self.record_count += 1
            except OSError as exc:
                self._stop_recording(f"Recording stopped: {exc}", failed=True)
        self.dirty = True

    def on_stream_failed(self, msg: StreamFailed) -> None:
        self.subscription_failed = True
        self.notice(f"Service connection lost: {msg.error.message}. Quit and reattach.", failed=True)
        self.dirty = True

    def on_resize(self) -> None:
        self.dirty = True

    def tick(self) -> None:
        if not self.is_running or self.modal_open():
            return
        now = time.monotonic()
        if self.dirty or now - self.last_draw > 1.0:
            if not self.query("#masthead"):
                return
            self.dirty = False
            self.last_draw = now
            self.draw()

    def _xy_charts(self) -> list[str]:
        return [c for c in self.charts if c != "smith"][:4]

    def _sync_layout(self) -> None:
        show_smith = "smith" in self.charts
        self.query_one("#smith-col").styles.display = "block" if show_smith else "none"
        xy = self._xy_charts()
        self.query_one("#xy-area").styles.display = "block" if xy else "none"
        self.query_one("#xy-row-0").styles.display = "block" if len(xy) >= 1 else "none"
        self.query_one("#xy-row-1").styles.display = "block" if len(xy) >= 2 else "none"
        # Layout mapping: 1->slot0, 2->slot0+slot2 (stacked!), 3->slot0,slot1 + slot2, 4->2x2 grid
        slot_vis = [False, False, False, False]
        if len(xy) == 1:
            slot_vis[0] = True
        elif len(xy) == 2:
            slot_vis[0] = slot_vis[2] = True
        elif len(xy) == 3:
            slot_vis[0] = slot_vis[1] = slot_vis[2] = True
        elif len(xy) >= 4:
            slot_vis = [True, True, True, True]
        for idx, vis in enumerate(slot_vis):
            self.query_one(f"#xy-slot-{idx}").styles.display = "block" if vis else "none"
        self.dirty = True

    def _stale(self) -> bool:
        if not self.report or self.subscription_failed:
            return True
        if self.report["connection"]["state"] != "connected" or self.live_f is None:
            return True
        last_t = max(self.live_last_t, (self.sweep or {}).get("sample_monotonic", 0.0))
        age = time.monotonic() - last_t
        dur = (self.sweep or {}).get("duration_s") or 0.0
        return self.report["acquisition"]["running"] and age > max(STALE_SECONDS, 3 * dur)

    def draw(self) -> None:
        self.draw_header()
        self.draw_chartbar()
        self.draw_charts()
        self.draw_markers_panel()
        self.draw_readout()

    def draw_header(self) -> None:
        report = self.report
        if not report:
            return
        dev = report.get("device") or {}
        conn = report.get("connection") or {}
        acq = report.get("acquisition") or {}
        ident = report.get("identity") or {}
        cal = report.get("calibration") or {}
        hw = report.get("hardware_status") or {}

        state = "service lost" if self.subscription_failed else conn.get("state", "connecting")
        if state == "connected" and self._stale():
            state = "stale"
        if state == "connected" and not acq.get("running"):
            state = "paused"
        reason = conn.get("waiting_for")
        if state in ("waiting", "reconnecting") and reason:
            state = {
                "absent": "waiting for usb",
                "permission": "no access",
                "busy": "busy (claimed by GUI?)",
            }.get(reason, reason.replace("_", " "))
        color = {"connected": TEAL, "paused": AMBER}.get(state, ROSE)

        line = Text()
        line.append("librevnactl", style=f"bold {AMBER}")
        line.append(f"  {dev.get('model') or 'LibreVNA'}")
        if dev.get("firmware"):
            line.append(f" fw {dev['firmware']}", style="dim")
        line.append(f"  ● {state.upper()}", style=f"bold {color}")
        if conn.get("state") == "reconnecting" and conn.get("retry_in_s") is not None:
            line.append(f" · {conn['retry_in_s']:.0f}s", style=color)
        if ident.get("serial"):
            line.append(f"  SN {ident['serial']}", style="dim")
        line.append("  owner" if self.owns_service else "  attached", style="dim")
        if self.demo:
            line.append("  DEMO", style=f"bold {AMBER}")

        # Calibration badge
        if cal.get("enabled") and cal.get("active"):
            interp = (cal.get("interpolation") or "none").upper()
            c_col = TEAL if interp == "EXACT" else (AMBER if interp == "INTERPOLATED" else ROSE)
            ports_s = ",".join(str(p) for p in (cal.get("ports") or []))
            line.append(f"  CAL {cal.get('type')}[{ports_s}] {interp}", style=f"bold {c_col}")
        else:
            line.append("  CAL OFF", style="dim")

        if hw:
            warn = []
            if not hw.get("source_locked", True) or not hw.get("lo1_locked", True):
                warn.append("UNLOCKED")
            if hw.get("adc_overload"):
                warn.append("OVERLOAD")
            if warn:
                line.append("  " + " ".join(warn), style=f"bold {ROSE}")
            else:
                line.append(
                    f"  PLL {hw.get('temp_source_c', 0)}°/{hw.get('temp_lo1_c', 0)}° MCU {hw.get('temp_mcu_c', 0)}°C",
                    style="dim",
                )

        if acq.get("sweep_duration_s"):
            rate = acq.get("sweeps_per_s")
            line.append(f"  {acq['sweep_duration_s']:4.2f}s" + (f" · {rate:4.1f}/s" if rate else ""), style="dim")
        if self.record_file is not None:
            line.append(f"  ● REC {self.record_count}", style=f"bold {ROSE}")
        self.query_one("#masthead", Static).update(line)
        self._connection_notice(conn)

        s = report.get("settings") or {}
        if "start_hz" not in s:
            return
        start, stop = s["start_hz"], s["stop_hz"]
        bar = Text()

        def item(lbl: str, val: str, key: str | None = None):
            bar.append(f"{lbl} ", style="dim")
            bar.append(val, style="bold")
            if key:
                bar.append(f" {key}", style=f"dim {AMBER}")
            bar.append("  ")

        item("CTR", format_frequency((start + stop) / 2), "f")
        item("SPAN", format_frequency(stop - start), "w")
        item("START", format_frequency(start), "a")
        item("STOP", format_frequency(stop), "z")
        item("IFBW", format_frequency(s.get("ifbw_hz", 1000)), "r")
        item("PWR", f"{s.get('power_dbm', -10):g}dBm", "t")
        item("PTS", str(s.get("points", 501)), "p")
        item("AVG", str(s.get("averaging", 1)), "g")
        item("PORT", ",".join(str(x) for x in (s.get("excited_ports") or [1, 2])), "u")
        if self.auto_fit:
            item("SCALE", "AUTO", "F/A")
        elif self.chart_ranges:
            item("SCALE", "FIT-LOCK", "A/F/V")
        else:
            item("REF", f"{self.ref_db:g}dB {self.range_db / 10:g}/div", "[] {}")
        dut = str(s.get("dut_name") or "").strip()
        item("DUT", dut[:20] if dut else "—", "N")
        self.query_one("#settings", Static).update(bar)

    def draw_chartbar(self) -> None:
        t = Text()
        for key, (name, label) in CHARTS.items():
            active = name in self.charts
            t.append(f" {key}", style=f"bold {AMBER}" if active else "dim")
            t.append(f" {label} ", style=f"bold {TEAL}" if active else "dim")
        self.query_one("#chartbar", Static).update(t)

    @staticmethod
    def _safe_extrema(y: np.ndarray, *, maximum: bool = False) -> int | None:
        if not np.any(np.isfinite(y)):
            return None
        return int(np.nanargmax(y) if maximum else np.nanargmin(y))

    def _show_scan_cursor(self) -> bool:
        """Show scanning cursor for >=1500 points or slow sweeps (>=1.5 s); auto-hide on fast <1500 pt sweeps."""
        if not self.report or not self.report["acquisition"]["running"] or self.live_f is None:
            return False
        pts = len(self.live_f)
        if pts >= 1500:
            return True
        acq = self.report.get("acquisition") or {}
        dur = acq.get("sweep_duration_s")
        if dur is not None:
            return float(dur) >= 1.5
        s = self.report.get("settings") or {}
        ifbw = max(1, int(s.get("ifbw_hz", 5000)))
        n_ports = max(1, len(s.get("excited_ports") or [1, 2]))
        est_dur = pts * n_ports * ((1.0 / ifbw) + (int(s.get("dwell_us", 0)) * 1e-6) + 0.0003)
        return est_dur >= 1.5

    @staticmethod
    def _interp_at(f: np.ndarray, arr: np.ndarray, freq_hz: float):
        """Linearly interpolate a scalar or complex array at exact freq_hz within [f[0], f[-1]]."""
        n = len(f)
        if n == 0:
            return np.nan
        if n == 1:
            return arr[0]
        hi = int(np.searchsorted(f, freq_hz))
        if hi <= 0:
            return arr[0]
        if hi >= n:
            return arr[-1]
        lo = hi - 1
        f0, f1 = float(f[lo]), float(f[hi])
        v0, v1 = arr[lo], arr[hi]
        if not np.isfinite(v0) or not np.isfinite(v1):
            return v0 if abs(freq_hz - f0) <= abs(f1 - freq_hz) else v1
        if f1 == f0:
            return v0
        t = (freq_hz - f0) / (f1 - f0)
        return v0 + (v1 - v0) * t

    def _smith_markers(self, f: np.ndarray, s11: np.ndarray) -> list[dict]:
        if not len(f):
            return []
        if self.markers:
            out: list[dict] = []
            for m in self.markers:
                mf = float(m["frequency_hz"])
                if f[0] <= mf <= f[-1]:
                    g = complex(self._interp_at(f, s11, mf))
                    if np.isfinite(g):
                        out.append({"id": int(m["id"]), "gamma": g, "label": f"M{m['id']}"})
            return out
        if self.marker_index is not None and 0 <= self.marker_index < len(f):
            return [{"id": 1, "idx": self.marker_index, "label": "M1"}]
        return []

    def _xy_markers(self, f: np.ndarray, fmt_freq_val) -> list[dict]:
        if not len(f):
            return []
        source = self.markers
        if not source and self.marker_index is not None and 0 <= self.marker_index < len(f):
            source = [{"id": 1, "frequency_hz": float(f[self.marker_index]), "label": "M1"}]
        out: list[dict] = []
        for m in source:
            mf = float(m["frequency_hz"])
            if not (f[0] <= mf <= f[-1]):
                continue
            mid = int(m["id"])
            val_s = fmt_freq_val(mf)
            out.append({"id": mid, "x": mf, "label": f"M{mid}", "value": val_s})
        return out

    def draw_charts(self) -> None:
        if self.live_f is None or self.live_s11 is None:
            return
        f = self.live_f
        s11 = self.live_s11
        s21 = self.live_s21
        s12 = self.live_s12
        s22 = self.live_s22
        assert s21 is not None and s12 is not None and s22 is not None
        z0 = self.live_z0
        stale = self._stale()
        show_scan = self._show_scan_cursor()
        scan_x = self.scan_hz if show_scan else None
        scan_idx = self.scan_index if show_scan else None
        marker_x = float(f[self.marker_index]) if (self.marker_index is not None and 0 <= self.marker_index < len(f)) else None

        if "smith" in self.charts:
            w = self.query_one("#chart-smith", ChartWidget)
            if w.size.width > 0 and w.size.height > 0:
                w.show_rows(render.render_smith_chart(
                    w.size.width, w.size.height, s11, s22,
                    markers=self._smith_markers(f, s11),
                    scan_idx=scan_idx, stale=stale, subtitle=f"Z0={z0:g}Ω",
                ))

        xy = self._xy_charts()
        slot_ids = (
            ["#xy-slot-0"] if len(xy) == 1
            else ["#xy-slot-0", "#xy-slot-2"] if len(xy) == 2
            else ["#xy-slot-0", "#xy-slot-1", "#xy-slot-2"] if len(xy) == 3
            else ["#xy-slot-0", "#xy-slot-1", "#xy-slot-2", "#xy-slot-3"]
        )
        db_range = (self.ref_db - self.range_db, self.ref_db)

        for name, sid in zip(xy, slot_ids):
            w = self.query_one(sid, ChartWidget)
            if w.size.width <= 0 or w.size.height <= 0:
                continue
            rows = self._render_single_xy(
                name, w.size.width, w.size.height, f, s11, s21, s12, s22, z0, db_range, marker_x, scan_x, stale
            )
            w.show_rows(rows)

    def _y_range_for(self, name: str, values: np.ndarray, *, is_db: bool = True,
                     min_span: float = 2.0, floor=None, ceiling=None) -> tuple[float, float]:
        if self.auto_fit:
            if is_db:
                rng = render.fit_db_range(values, self.chart_ranges.get(name), hysteresis=True)
            else:
                rng = render.nice_y_range(values, min_span=min_span, floor=floor, ceiling=ceiling)
            self.chart_ranges[name] = rng
            return rng
        if name in self.chart_ranges:
            return self.chart_ranges[name]
        if is_db:
            return (self.ref_db - self.range_db, self.ref_db)
        return render.nice_y_range(values, min_span=min_span, floor=floor, ceiling=ceiling)

    def _render_single_xy(self, name, width, height, f, s11, s21, s12, s22, z0, db_range, marker_x, scan_x, stale):
        x_rng = (float(f[0]), float(f[-1]))

        def _fmt_db(arr):
            def _fn(mf: float) -> str:
                v = float(self._interp_at(f, arr, mf))
                return f"{v:+.1f}dB" if np.isfinite(v) else ""
            return _fn

        if name == "s11_db":
            y = mathlib.db(s11)
            series = [(f, y, "live")]
            if self.hold_enabled and self.hold_s11_db is not None and len(self.hold_s11_db) == len(f):
                series.insert(0, (f, self.hold_s11_db, "hold"))
            yr = self._y_range_for(name, y, is_db=True)
            best = self._safe_extrema(y, maximum=False)
            sub = f"min {y[best]:+6.2f} dB @ {format_frequency_fixed(f[best], 3, unit=True)}" if best is not None else "scanning…"
            y_fmt = "{:.1f}" if (yr[1] - yr[0]) <= 12.0 else "{:.0f}"
            return render.render_xy_chart(width, height, "S11 · Return Loss (dB)", series, x_rng, yr,
                                          y_fmt=y_fmt, hlines=[(self.threshold_db, "limit")],
                                          markers=self._xy_markers(f, _fmt_db(y)), scan_x=scan_x, stale=stale, subtitle=sub)
        if name == "s21_db":
            y = mathlib.db(s21)
            series = [(f, y, "live")]
            if self.hold_enabled and self.hold_s21_db is not None and len(self.hold_s21_db) == len(f):
                series.insert(0, (f, self.hold_s21_db, "hold"))
            yr = self._y_range_for(name, y, is_db=True)
            peak = self._safe_extrema(y, maximum=True)
            sub = f"max {y[peak]:+6.2f} dB @ {format_frequency_fixed(f[peak], 3, unit=True)}" if peak is not None else "scanning…"
            y_fmt = "{:.1f}" if (yr[1] - yr[0]) <= 12.0 else "{:.0f}"
            return render.render_xy_chart(width, height, "S21 · Transmission (dB)", series, x_rng, yr,
                                          y_fmt=y_fmt, markers=self._xy_markers(f, _fmt_db(y)), scan_x=scan_x, stale=stale, subtitle=sub)
        if name == "s22_db":
            y = mathlib.db(s22)
            yr = self._y_range_for(name, y, is_db=True)
            best = self._safe_extrema(y, maximum=False)
            sub = f"min {y[best]:+6.2f} dB @ {format_frequency_fixed(f[best], 3, unit=True)}" if best is not None else "scanning…"
            y_fmt = "{:.1f}" if (yr[1] - yr[0]) <= 12.0 else "{:.0f}"
            return render.render_xy_chart(width, height, "S22 · Port 2 Return Loss (dB)", [(f, y, "live")], x_rng, yr,
                                          y_fmt=y_fmt, hlines=[(self.threshold_db, "limit")],
                                          markers=self._xy_markers(f, _fmt_db(y)), scan_x=scan_x, stale=stale, subtitle=sub)
        if name == "s12_db":
            y = mathlib.db(s12)
            yr = self._y_range_for(name, y, is_db=True)
            peak = self._safe_extrema(y, maximum=True)
            sub = f"max {y[peak]:+6.2f} dB @ {format_frequency_fixed(f[peak], 3, unit=True)}" if peak is not None else "scanning…"
            y_fmt = "{:.1f}" if (yr[1] - yr[0]) <= 12.0 else "{:.0f}"
            return render.render_xy_chart(width, height, "S12 · Reverse Transmission (dB)", [(f, y, "live")], x_rng, yr,
                                          y_fmt=y_fmt, markers=self._xy_markers(f, _fmt_db(y)), scan_x=scan_x, stale=stale, subtitle=sub)
        if name == "swr":
            y = np.minimum(mathlib.swr(s11), 20.0)
            fin = y[np.isfinite(y)]
            hi = min(10.0, max(2.5, float(np.percentile(fin, 95)) * 1.15)) if len(fin) else 4.0
            yr = self.chart_ranges[name] if (not self.auto_fit and name in self.chart_ranges) else (1.0, hi)
            if self.auto_fit:
                self.chart_ranges[name] = yr
            best = self._safe_extrema(y, maximum=False)
            sub = f"min {y[best]:5.2f} @ {format_frequency_fixed(f[best], 3, unit=True)}" if best is not None else "scanning…"
            mks = self._xy_markers(
                f,
                lambda mf: (
                    (lambda v: (">20" if v >= 19.99 else f"{v:.2f}") if np.isfinite(v) else "")(float(self._interp_at(f, y, mf)))
                ),
            )
            return render.render_xy_chart(width, height, "SWR · S11", [(f, y, "live")], x_rng, yr,
                                          y_fmt="{:.1f}", hlines=[(2.0, "limit")],
                                          markers=mks, scan_x=scan_x, stale=stale, subtitle=sub)
        if name == "impedance":
            z = mathlib.impedance(s11, z0)
            r = np.clip(z.real, -500, 500)
            x = np.clip(z.imag, -500, 500)
            yr = self._y_range_for(name, np.concatenate([r, x]), is_db=False, min_span=20.0)
            def _fmt_z(mf: float) -> str:
                rv = float(self._interp_at(f, r, mf))
                xv = float(self._interp_at(f, x, mf))
                return f"{rv:.0f}{xv:+.0f}jΩ" if (np.isfinite(rv) and np.isfinite(xv)) else ""

            mks = self._xy_markers(f, _fmt_z)
            return render.render_xy_chart(width, height, "Impedance S11 (Ω · teal=R, amber=X)",
                                          [(f, x, "secondary"), (f, r, "live")], x_rng, yr,
                                          hlines=[(z0, "grid"), (0.0, "grid")],
                                          markers=mks, scan_x=scan_x, stale=stale)
        if name == "group_delay":
            valid = np.isfinite(s21)
            if np.count_nonzero(valid) >= 3:
                fv, sv = f[valid], s21[valid]
                gd_ns = mathlib.group_delay(fv, sv, aperture=5) * 1e9
            else:
                fv, gd_ns = f[:0], np.array([], dtype=float)
            yr = self._y_range_for(name, gd_ns, is_db=False, min_span=0.5)
            def _fmt_gd(mf: float) -> str:
                v = float(self._interp_at(fv, gd_ns, mf))
                return f"{v:.1f}ns" if np.isfinite(v) else ""

            mks = self._xy_markers(fv, _fmt_gd) if len(fv) else []
            return render.render_xy_chart(width, height, "S21 · Group Delay (ns)", [(fv, gd_ns, "live")], x_rng, yr,
                                          y_fmt="{:.1f}", markers=mks, scan_x=scan_x, stale=stale)
        if name == "tdr":
            try:
                if self.sweep is None:
                    return [[render.Segment(" TDR: waiting for first full sweep…", render.DIM)]]
                tf = np.asarray(self.sweep["frequencies_hz"], dtype=float)
                ts11 = mathlib.as_complex(self.sweep["s11"])
                res = mathlib.tdr(tf, ts11, mode="auto", window="hann", velocity_factor=0.66, z0=z0)
                dist = np.asarray(res["distance_m"], dtype=float)
                vals = np.asarray(res["values"], dtype=float)
                yr = self._y_range_for(name, vals, is_db=False, min_span=5.0)
                sub = f"{res['mode']} · res {res['resolution_m']*100:4.1f} cm · vf 0.66"
                return render.render_xy_chart(width, height, f"TDR S11 ({res['unit']})", [(dist, vals, "live")],
                                              (float(dist[0]), float(dist[-1])), yr, x_is_freq=False, x_unit="m",
                                              y_fmt="{:.0f}", stale=stale, subtitle=sub)
            except Exception as exc:
                return [[render.Segment(f" TDR unavailable: {exc}", render.DIM)]]
        return [[render.Segment(" ")]]

    def _eval_at_freq(self, freq_hz: float) -> dict | None:
        if self.live_f is None or self.live_s11 is None or not len(self.live_f):
            return None
        f = self.live_f
        if not (f[0] <= freq_hz <= f[-1]):
            return None
        s11, s21, s12, s22 = self.live_s11, self.live_s21, self.live_s12, self.live_s22
        assert s21 is not None and s12 is not None and s22 is not None
        a11 = complex(self._interp_at(f, s11, freq_hz))
        if not np.isfinite(a11):
            return None
        a21 = complex(self._interp_at(f, s21, freq_hz))
        a12 = complex(self._interp_at(f, s12, freq_hz))
        a22 = complex(self._interp_at(f, s22, freq_hz))
        return mathlib.point_values(float(freq_hz), a11, a21, a12, a22, z0=self.live_z0)

    def _evaluated_markers(self) -> list[tuple[dict, dict]]:
        if not self.markers or self.live_f is None or self.live_s11 is None:
            return []
        out: list[tuple[dict, dict]] = []
        for m in self.markers:
            pv = self._eval_at_freq(float(m["frequency_hz"]))
            if pv is not None:
                out.append((m, pv))
        return out

    def draw_markers_panel(self) -> None:
        panel = self.query_one("#markers-panel", Static)
        strip = self.query_one("#markers-strip", Static)
        evaluated = self._evaluated_markers()
        show_smith = "smith" in self.charts

        if show_smith:
            strip.styles.display = "none"
            if not evaluated:
                panel.styles.display = "none"
                return
            panel.styles.display = "block"
            txt = Text()
            txt.append("Markers", style=f"bold {AMBER}")
            txt.append("  M setup · !@#$ set · x/X del\n", style="dim")
            by_id = {int(m["id"]): pv for m, pv in evaluated}
            for i, (m, pv) in enumerate(evaluated):
                mid = int(m["id"])
                ptr = "▸" if mid == self.active_marker_id else " "
                freq_s = format_frequency(pv["frequency_hz"], 4)
                r_v = max(-999.0, min(999.0, pv["r_ohm"]))
                x_v = max(-999.0, min(999.0, pv["x_ohm"]))
                txt.append(f"{ptr}M{mid}", style=render.marker_style(mid))
                txt.append(f" {freq_s:>8s}", style="bold")
                txt.append(f"  11:{pv['s11_db']:+6.2f}", style=TEAL)
                txt.append(f" 21:{pv['s21_db']:+6.2f}", style=AMBER)
                txt.append(f" Z:{r_v:3.0f}{x_v:+4.0f}j", style="dim")
                if i < len(evaluated) - 1 or (1 in by_id and 2 in by_id):
                    txt.append("\n")
            if 1 in by_id and 2 in by_id:
                p1, p2 = by_id[1], by_id[2]
                df = p2["frequency_hz"] - p1["frequency_hz"]
                ds11 = p2["s11_db"] - p1["s11_db"]
                ds21 = p2["s21_db"] - p1["s21_db"]
                sign = "+" if df >= 0 else "-"
                txt.append(" Δ(2-1)", style=f"bold {AMBER}")
                txt.append(f" {sign}{format_frequency(abs(df), 3)}", style="bold")
                txt.append(f"  Δ11 {ds11:+6.2f}  Δ21 {ds21:+6.2f} dB", style="dim")
            panel.update(txt)
            return

        panel.styles.display = "none"
        if len(evaluated) < 2:
            strip.styles.display = "none"
            return
        strip.styles.display = "block"
        by_id = {int(m["id"]): pv for m, pv in evaluated}
        line = Text()
        for idx_i, (m, pv) in enumerate(evaluated):
            mid = int(m["id"])
            ptr = "▸" if mid == self.active_marker_id else ""
            if idx_i:
                line.append("   ")
            line.append(f"{ptr}M{mid} ", style=render.marker_style(mid))
            line.append(f"{format_frequency(pv['frequency_hz'], 4)} ", style="bold")
            line.append(f"S11 {pv['s11_db']:+6.2f}", style=TEAL)
            line.append(f" S21 {pv['s21_db']:+6.2f} dB", style=AMBER)
        if 1 in by_id and 2 in by_id:
            p1, p2 = by_id[1], by_id[2]
            df = p2["frequency_hz"] - p1["frequency_hz"]
            ds11 = p2["s11_db"] - p1["s11_db"]
            ds21 = p2["s21_db"] - p1["s21_db"]
            sign = "+" if df >= 0 else "-"
            line.append("   Δ(M2−M1) ", style=f"bold {AMBER}")
            line.append(f"{sign}{format_frequency(abs(df), 3)} ", style="bold")
            line.append(f"ΔS11 {ds11:+6.2f} ΔS21 {ds21:+6.2f} dB", style="dim")
        strip.update(line)

    def draw_readout(self) -> None:
        t = Text()
        if self.live_f is None or self.live_s11 is None:
            self.query_one("#readout", Static).update("Waiting for first sweep…")
            return
        f = self.live_f
        s11 = self.live_s11
        s21 = self.live_s21
        s12 = self.live_s12
        s22 = self.live_s22
        assert s21 is not None and s12 is not None and s22 is not None
        z0 = self.live_z0

        pv = None
        label = "BEST"
        lbl_style = render.PEAK
        if self.markers:
            active = next((m for m in self.markers if int(m["id"]) == self.active_marker_id), self.markers[0])
            pv = self._eval_at_freq(float(active["frequency_hz"]))
            if pv is not None:
                mid = int(active["id"])
                label = f"M{mid}"
                lbl_style = render.marker_style(mid)
        if pv is None:
            idx = self.marker_index
            if idx is None or not (0 <= idx < len(f)) or not np.isfinite(s11[idx]):
                idx = self._safe_extrema(mathlib.db(s11), maximum=False)
                label = "BEST"
                lbl_style = render.PEAK
            else:
                label = "MKR"
                lbl_style = render.MARKER_TEXT
            if idx is None:
                self.query_one("#readout", Static).update("Scanning…")
                return
            pv = mathlib.point_values(float(f[idx]), complex(s11[idx]), complex(s21[idx]), complex(s12[idx]), complex(s22[idx]), z0=z0)
        freq_s = format_frequency_fixed(pv["frequency_hz"], 4, unit=True)
        swr_s = ">99.9" if pv["swr"] >= 100.0 else f"{pv['swr']:5.2f}"
        r_val = max(-999.9, min(999.9, pv["r_ohm"]))
        x_val = max(-999.9, min(999.9, pv["x_ohm"]))
        t.append(f"{label:<4s} ", style=lbl_style)
        t.append(f"{freq_s}  ", style="bold")
        t.append(f"S11 {pv['s11_db']:+7.2f} dB  ", style=TEAL)
        t.append(f"SWR {swr_s}  ", style="bold")
        t.append(f"Z {r_val:6.1f}{x_val:+7.1f}jΩ  ", style="dim")
        t.append(f"S21 {pv['s21_db']:+7.2f} dB  ", style=AMBER)
        t.append(f"S12 {pv['s12_db']:+7.2f} dB  ", style="dim")
        t.append(f"S22 {pv['s22_db']:+7.2f} dB", style="dim")
        self.query_one("#readout", Static).update(t)

    def _connection_notice(self, conn: dict) -> None:
        err = conn.get("last_error") if conn.get("state") != "connected" else None
        msg = err and err.get("message")
        if msg == self.shown_error:
            return
        if msg:
            self.notice(f"Device unavailable: {msg}", failed=True)
        elif self.shown_error:
            self.notice("Connected to LibreVNA.")
        self.shown_error = msg

    def notice(self, message: str, *, failed: bool = False) -> None:
        w = self.query_one("#notice", Static)
        w.update(message)
        w.set_class(failed, "failed")

    def modal_open(self) -> bool:
        return isinstance(self.screen, ModalScreen)

    async def issue(self, operation: str, params: dict | None = None, *, success: str = "Applied."):
        if self.pending or self.subscription_failed:
            if self.subscription_failed:
                self.notice("Commands disabled: service connection lost.", failed=True)
            return None
        self.pending = True
        self.notice(f"Applying {operation}…")
        try:
            res = await asyncio.to_thread(self.client.request, operation, params or {})
            self.notice(success)
            self.dirty = True
            return res
        except Exception as exc:
            err = control_error(exc)
            self.notice(f"{err.code}: {err.message}", failed=True)
            return None
        finally:
            self.pending = False

    def _settings(self) -> dict:
        return (self.report or {}).get("settings") or {}

    # -- actions -------------------------------------------------------------------------

    async def action_toggle_acquire(self):
        if self.modal_open() or not self.report:
            return
        running = not self.report["acquisition"]["running"]
        await self.issue("acquire", {"running": running}, success="Sweeping." if running else "Paused.")

    def action_edit(self, field: str):
        if self.modal_open() or self.pending:
            return
        s = self._settings()
        if "start_hz" not in s:
            return
        start, stop = s["start_hz"], s["stop_hz"]
        forms = {
            "center": ("Center frequency", format_frequency((start + stop) / 2), "Type number then k / M / G tile (e.g. 5.8G).", parse_frequency, FREQ_UNITS),
            "span": ("Span", format_frequency(stop - start), "Type number then k / M / G tile (e.g. 400M).", parse_frequency, FREQ_UNITS),
            "start": ("Start frequency", format_frequency(start), "Type number then k / M / G tile.", parse_frequency, FREQ_UNITS),
            "stop": ("Stop frequency", format_frequency(stop), "Type number then k / M / G tile.", parse_frequency, FREQ_UNITS),
            "ifbw": ("IF Bandwidth", format_frequency(s.get("ifbw_hz", 1000)), f"{DEFAULT_MIN_IFBW} Hz – {DEFAULT_MAX_IFBW} Hz (narrower = cleaner, slower).", parse_ifbw, IFBW_UNITS),
            "power_dbm": ("Excitation Power (dBm)", f"{s.get('power_dbm', -10):g}", f"{DEFAULT_MIN_POWER_DBM:g} to {DEFAULT_MAX_POWER_DBM:g} dBm.", parse_power_dbm, ()),
            "points": ("Sweep Points", str(s.get("points", 501)), "2..4501 hardware (>4501 segmented; accepts e.g. 501 or 2k).", parse_points, ()),
            "averaging": ("Complex Averaging", str(s.get("averaging", 1)), "1..64 sweeps averaged in complex domain.", lambda t: int(t), ()),
        }
        title, val, hint, parse_fn, units = forms[field]

        async def _done(result):
            if result is not None:
                await self.issue("configure", {field: result}, success=f"Updated {field}.")

        self.push_screen(ValueScreen(title, val, hint, parse_fn, units), _done)

    async def action_cycle_ports(self):
        if self.modal_open():
            return
        cur = tuple(self._settings().get("excited_ports") or [1, 2])
        nxt = [1] if cur == (1, 2) else ([2] if cur == (1,) else [1, 2])
        await self.issue("configure", {"excited_ports": nxt}, success=f"Excited ports: {nxt}")

    def action_calibration(self):
        if self.modal_open():
            return
        self.push_screen(CalibrationScreen(self.client, self.report, demo=self.demo), lambda _: setattr(self, "dirty", True))

    async def action_toggle_cal(self):
        if self.modal_open() or not self.report:
            return
        cal = self.report.get("calibration") or {}
        if not cal.get("active"):
            self.action_calibration()
            return
        enabled = not bool(cal.get("enabled"))
        await self.issue("cal_enable", {"enabled": enabled}, success=f"Calibration {'ON' if enabled else 'OFF'}.")

    def action_deembed(self):
        if self.modal_open() or not self.report:
            return
        de = self.report.get("deembedding") or {}
        p1 = (de.get("port1") or {}).get("delay_s", 0.0)
        p2 = (de.get("port2") or {}).get("delay_s", 0.0)
        z0 = de.get("z0_ohm", 50.0)
        opts = [
            (f"Port 1 electrical delay (currently {p1*1e12:.2f} ps)", "p1_delay"),
            (f"Port 2 electrical delay (currently {p2*1e12:.2f} ps)", "p2_delay"),
            ("Auto-fit Port 1 extension (connect Open to Port 1)", "auto_p1"),
            ("Auto-fit Port 2 extension (connect Open to Port 2)", "auto_p2"),
            (f"System impedance Z0 renormalization (currently {z0:g} Ω)", "z0"),
            ("Reset all de-embedding to defaults", "reset"),
        ]

        async def _chosen(choice):
            if choice == "reset":
                await self.issue("deembed_set", {"reset": True}, success="De-embedding reset.")
            elif choice == "auto_p1":
                await self.issue("deembed_autofit", {"port": 1, "standard": "open", "sweeps": 3}, success="Port 1 extension auto-fitted.")
            elif choice == "auto_p2":
                await self.issue("deembed_autofit", {"port": 2, "standard": "open", "sweeps": 3}, success="Port 2 extension auto-fitted.")
            elif choice in ("p1_delay", "p2_delay"):
                key = "port1_delay" if choice == "p1_delay" else "port2_delay"
                cur_ps = (p1 if choice == "p1_delay" else p2) * 1e12

                async def _apply(val):
                    if val is not None:
                        await self.issue("deembed_set", {key: val}, success=f"Set {key}.")

                self.push_screen(ValueScreen(f"Set {key}", f"{cur_ps:g}ps", "One-way delay e.g. 50ps, 1.2ns, 0", parse_time_s, TIME_UNITS), _apply)
            elif choice == "z0":
                async def _apply_z(val):
                    if val is not None:
                        await self.issue("deembed_set", {"z0_ohm": val}, success=f"Renormalized to {val:g} Ω.")

                self.push_screen(ValueScreen("System Reference Impedance Z0 (Ω)", f"{z0:g}", "1..1000 Ω (default 50)", float), _apply_z)

        self.push_screen(ChoiceScreen("De-embedding (Port Extension & Impedance Z0)", opts), _chosen)

    async def action_preset(self):
        if self.modal_open():
            return

        def _done(result):
            if isinstance(result, dict) and result.get("report"):
                rep = result["report"]
                view = ((rep.get("settings") or {}).get("view") or {})
                if view.get("charts"):
                    valid = [c for c in view["charts"] if c in CHART_ORDER]
                    if valid:
                        self.charts = valid
                        self._sync_layout()
                if view.get("threshold_db") is not None:
                    self.threshold_db = float(view["threshold_db"])
                self._save_display()
                self.notice(f"Applied preset {result['applied']}.")
            self.dirty = True

        self.push_screen(
            PresetScreen(self.client, self.report, charts=list(self.charts), threshold_db=self.threshold_db),
            _done,
        )

    def action_toggle_chart(self, name: str):
        if self.modal_open():
            return
        if name in self.charts:
            if len(self.charts) > 1:
                self.charts.remove(name)
        else:
            self.charts.append(name)
        self._sync_layout()
        self._save_display()

    def action_default_charts(self):
        if not self.modal_open():
            self.charts = list(DEFAULT_CHARTS)
            self._sync_layout()
            self._save_display()

    async def action_zoom(self, factor: float):
        s = self._settings()
        if self.modal_open() or "start_hz" not in s:
            return
        limits = (self.report.get("device") or {}).get("limits") or {"min_hz": 0, "max_hz": 6_000_000_000, "max_harmonic_hz": 18_000_000_000}
        max_f = limits["max_harmonic_hz"] if s.get("harmonic") else limits["max_hz"]
        if self.sweep and self.marker_index is not None:
            ctr = float(self.sweep["frequencies_hz"][self.marker_index])
        else:
            ctr = (s["start_hz"] + s["stop_hz"]) * 0.5
        span = max(1000.0, (s["stop_hz"] - s["start_hz"]) * float(factor))
        span = min(span, max_f - limits["min_hz"])
        start = max(limits["min_hz"], min(max_f - span, ctr - span * 0.5))
        await self.issue("configure", {"start": round(start), "stop": round(start + span)}, success="Zoomed.")

    async def action_pan(self, fraction: float):
        s = self._settings()
        if self.modal_open() or "start_hz" not in s:
            return
        limits = (self.report.get("device") or {}).get("limits") or {"min_hz": 0, "max_hz": 6_000_000_000, "max_harmonic_hz": 18_000_000_000}
        max_f = limits["max_harmonic_hz"] if s.get("harmonic") else limits["max_hz"]
        span = s["stop_hz"] - s["start_hz"]
        start = max(limits["min_hz"], min(max_f - span, s["start_hz"] + span * float(fraction)))
        await self.issue("configure", {"start": round(start), "stop": round(start + span)}, success="Panned.")

    def action_marker(self, step: int):
        if self.modal_open() or self.live_f is None or not len(self.live_f):
            return
        n = len(self.live_f)
        if self.marker_index is None:
            idx = n // 2
        else:
            idx = max(0, min(n - 1, self.marker_index + int(step)))
        self._set_active_marker_index(idx, immediate=False)

    def action_jump_best(self):
        if self.modal_open() or self.live_f is None or self.live_s11 is None:
            return
        best = self._safe_extrema(mathlib.db(self.live_s11), maximum=False)
        if best is None:
            return
        self._set_active_marker_index(best, immediate=True)
        self._save_display()

    def action_jump_s21(self):
        if self.modal_open() or self.live_f is None or self.live_s21 is None:
            return
        peak = self._safe_extrema(mathlib.db(self.live_s21), maximum=True)
        if peak is None:
            return
        self._set_active_marker_index(peak, immediate=True)
        self._save_display()

    async def action_center_marker(self):
        if self.modal_open() or self.live_f is None or self.marker_index is None:
            return
        f = float(self.live_f[self.marker_index])
        await self.issue("configure", {"center": round(f)}, success=f"Centered on {format_frequency(f, unit=True)}.")

    def action_ref(self, delta: int):
        if self.modal_open():
            return
        self.auto_fit = False
        self.ref_db = max(-60.0, min(40.0, self.ref_db + float(delta)))
        for name in ("s11_db", "s21_db", "s22_db", "s12_db"):
            if name in self.chart_ranges:
                lo, hi = self.chart_ranges[name]
                self.chart_ranges[name] = (max(-140.0, lo + float(delta)), min(40.0, hi + float(delta)))
        self._save_display()
        self.dirty = True

    def action_scale(self, delta: int):
        if self.modal_open():
            return
        self.auto_fit = False
        self.range_db = max(10.0, min(140.0, self.range_db + float(delta)))
        for name in ("s11_db", "s21_db", "s22_db", "s12_db"):
            if name in self.chart_ranges:
                lo, hi = self.chart_ranges[name]
                new_span = max(4.0, min(140.0, (hi - lo) + float(delta)))
                self.chart_ranges[name] = (max(-140.0, hi - new_span), hi)
        self._save_display()
        self.dirty = True

    def action_autoscale(self):
        """One-shot tight per-chart Fit & Lock (ideal while tuning an antenna/filter)."""
        if self.modal_open() or not self.sweep:
            return
        sw = self.sweep
        f = np.asarray(sw["frequencies_hz"], dtype=float)
        z0 = float(sw.get("z0_ohm", 50.0))
        s11 = mathlib.as_complex(sw["s11"])
        s21 = mathlib.as_complex(sw["s21"])
        s12 = mathlib.as_complex(sw["s12"])
        s22 = mathlib.as_complex(sw["s22"])
        self.auto_fit = False
        self.chart_ranges["s11_db"] = render.fit_db_range(mathlib.db(s11))
        self.chart_ranges["s21_db"] = render.fit_db_range(mathlib.db(s21))
        self.chart_ranges["s22_db"] = render.fit_db_range(mathlib.db(s22))
        self.chart_ranges["s12_db"] = render.fit_db_range(mathlib.db(s12))
        swr_y = np.minimum(mathlib.swr(s11), 20.0)
        self.chart_ranges["swr"] = (1.0, min(10.0, max(2.5, float(np.percentile(swr_y, 95)) * 1.15)))
        z = mathlib.impedance(s11, z0)
        self.chart_ranges["impedance"] = render.nice_y_range(
            np.concatenate([np.clip(z.real, -500, 500), np.clip(z.imag, -500, 500)]), min_span=20.0
        )
        self.chart_ranges["group_delay"] = render.nice_y_range(mathlib.group_delay(f, s21, aperture=5) * 1e9, min_span=0.5)
        self._save_display()
        self.notice("Fitted & locked every chart to current trace (F for live auto-fit, V to reset).")
        self.dirty = True

    def action_toggle_autofit(self):
        if self.modal_open():
            return
        self.auto_fit = not self.auto_fit
        if self.auto_fit:
            self.chart_ranges.clear()
            self.notice("Live per-chart Auto-Fit ON (A to lock current fit).")
        else:
            self.notice("Live Auto-Fit OFF — current chart scales locked (A to re-fit, V to reset).")
        self._save_display()
        self.dirty = True

    def action_reset_scale(self):
        if self.modal_open():
            return
        self.auto_fit = False
        self.chart_ranges.clear()
        self.ref_db = self.app_config.display.ref_db
        self.range_db = self.app_config.display.range_db
        self._save_display()
        self.notice(f"Reset to fixed scale ({self.ref_db:g} dB ref, {self.range_db:g} dB span).")
        self.dirty = True

    def action_toggle_hold(self):
        if not self.modal_open():
            self.hold_enabled = not self.hold_enabled
            self._save_display()
            self.dirty = True

    def action_clear_hold(self):
        if not self.modal_open():
            self.hold_s11_db = self.hold_s21_db = None
            self.hold_key = None
            self.dirty = True

    def set_marker_frequency(self, marker_id: int, freq_hz: float) -> None:
        mid = int(marker_id)
        self.active_marker_id = mid
        existing = next((m for m in self.markers if int(m["id"]) == mid), None)
        lbl = (existing or {}).get("label") or f"M{mid}"
        updated = [m for m in self.markers if int(m["id"]) != mid]
        updated.append({"id": mid, "frequency_hz": float(freq_hz), "label": lbl})
        self.markers = sorted(updated, key=lambda m: int(m["id"]))
        self._sync_marker_index_from_markers()
        self._push_markers_now()
        self._save_display()
        self.dirty = True

    def remove_marker(self, marker_id: int) -> None:
        mid = int(marker_id)
        self.markers = [m for m in self.markers if int(m["id"]) != mid]
        if self.active_marker_id == mid:
            self.active_marker_id = int(self.markers[0]["id"]) if self.markers else 1
        self._sync_marker_index_from_markers()
        self._push_markers_now()
        self._save_display()
        self.dirty = True

    def clear_all_markers(self) -> None:
        self.markers = []
        self.marker_index = None
        self.active_marker_id = 1
        self._push_markers_now()
        self._save_display()
        self.dirty = True

    def open_marker_value_prompt(self, marker_id: int, *, on_done=None) -> None:
        mid = int(marker_id)
        existing = next((m for m in self.markers if int(m["id"]) == mid), None)
        s = self._settings()
        if existing is not None:
            init_val = format_frequency(float(existing["frequency_hz"]))
        elif "start_hz" in s and "stop_hz" in s:
            init_val = format_frequency((s["start_hz"] + s["stop_hz"]) * 0.5)
        else:
            init_val = ""

        def _parse_marker_freq(text: str):
            raw = text.strip()
            if not raw or raw.lower() in ("off", "none", "del", "delete", "clear"):
                return ("delete", None)
            hz = parse_frequency(raw)
            if hz < 0 or hz > 20_000_000_000:
                raise ValueError("Frequency must be 0 Hz .. 20 GHz")
            return ("set", float(hz))

        def _apply(res):
            if res is not None:
                kind, val = res
                if kind == "delete":
                    self.remove_marker(mid)
                    self.notice(f"Removed M{mid}.")
                else:
                    self.set_marker_frequency(mid, val)
                    self.notice(f"Set M{mid} = {format_frequency(val, 4, unit=True)}.")
            if on_done is not None:
                on_done(res)

        self.push_screen(
            ValueScreen(
                f"Marker M{mid} Frequency",
                init_val,
                "Type number then k / M / G tile (e.g. 5.8G). Leave blank or enter 'off' to remove.",
                _parse_marker_freq,
                FREQ_UNITS,
            ),
            _apply,
        )

    def action_markers_setup(self):
        if self.modal_open():
            return
        self.push_screen(MarkerScreen(self), lambda _: setattr(self, "dirty", True))

    def action_edit_marker(self, marker_id: int):
        if self.modal_open() or self.pending:
            return
        self.open_marker_value_prompt(marker_id)

    def action_delete_marker(self):
        if self.modal_open() or not self.markers:
            return
        removed = self.active_marker_id
        self.remove_marker(removed)
        self.notice(f"Removed M{removed}.")

    def action_clear_markers(self):
        if self.modal_open():
            return
        self.clear_all_markers()
        self.notice("Cleared all markers.")

    def action_store_memory(self):
        if self.modal_open() or not self.sweep:
            return
        stamp = datetime.now(timezone.utc).strftime("trace-%H%M%S")

        async def _done(name):
            if name:
                await self.issue("memory_store", {"name": name}, success=f"Stored live trace as {name!r}.")

        self.push_screen(ValueScreen("Store live trace", stamp, "Name for shared memory trace", lambda t: t), _done)

    def action_edit_dut(self):
        if self.modal_open() or self.pending:
            return
        cur = str(self._settings().get("dut_name") or "")

        def _parse_dut(text: str) -> str:
            val = text.strip()
            if len(val) > 80:
                raise ValueError("DUT name must be at most 80 characters")
            if any(ord(c) < 32 or ord(c) == 127 for c in val):
                raise ValueError("DUT name cannot contain control characters")
            return val

        async def _done(result):
            if result is not None:
                msg = f"DUT name set to {result!r}." if result else "Cleared DUT name."
                await self.issue("configure", {"dut_name": result}, success=msg)

        self.push_screen(
            ValueScreen(
                "DUT Name",
                cur,
                "Included in Touchstone (.s2p) export filenames & headers (leave blank to clear).",
                _parse_dut,
            ),
            _done,
        )

    def action_export_s2p(self):
        if self.modal_open() or not self.sweep:
            return
        sw = self.sweep
        dut = str(self._settings().get("dut_name") or "").strip()
        try:
            self.save_dir.mkdir(parents=True, exist_ok=True)
            fname = touchstone.default_filename(sw, ports=2, dut_name=dut)
            dest = self.save_dir / fname
            if dest.exists():
                stem, suffix = dest.stem, dest.suffix
                for idx in range(2, 100):
                    cand = self.save_dir / f"{stem}_{idx}{suffix}"
                    if not cand.exists():
                        dest = cand
                        break
            comments = [f"Exported from librevnactl TUI (cal={sw.get('cal_interpolation', 'none')})"]
            if dut:
                comments.insert(0, f"DUT: {dut}")
            path = touchstone.write(
                dest,
                sw["frequencies_hz"],
                mathlib.as_complex(sw["s11"]),
                mathlib.as_complex(sw["s21"]),
                mathlib.as_complex(sw["s12"]),
                mathlib.as_complex(sw["s22"]),
                ports=2,
                comments=comments,
                z0=float(sw.get("z0_ohm", 50.0)),
            )
            self.notice(f"Exported full 2-port Touchstone to {path}")
        except Exception as exc:
            self.notice(f"Export failed: {exc}", failed=True)

    def action_toggle_record(self):
        if self.modal_open():
            return
        if self.record_file is not None:
            self._stop_recording(f"Recording saved ({self.record_count} sweeps).")
            return
        try:
            self.save_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            path = self.save_dir / f"sweeps-{stamp}.jsonl"
            self.record_file = path.open("x", encoding="utf-8")
            self.record_count = 0
            self.notice(f"Recording sweeps to {path}; press R to stop.")
        except OSError as exc:
            self.notice(f"Could not start recording: {exc}", failed=True)
        self.dirty = True

    def _stop_recording(self, message: str, *, failed: bool = False) -> None:
        if self.record_file is not None:
            self.record_file.close()
            self.record_file = None
        self.notice(message, failed=failed)
        self.dirty = True

    async def action_toggle_lock(self):
        if self.modal_open():
            return
        if self.lock_token:
            self.client.lock = self.lock_token
            await self.issue("unlock", {}, success="Released control lock.")
            self.lock_token = self.client.lock = None
        else:
            res = await self.issue("lock", {"purpose": "TUI measurement"}, success="Locked control.")
            if res and res.get("token"):
                self.lock_token = self.client.lock = res["token"]

    async def action_take_control(self):
        if not self.modal_open():
            await self.issue("take", {}, success="Took control.")

    def action_show_web(self):
        if self.modal_open():
            return
        if self.web_link:
            self.notice(f"Web UI: {self.web_link}  (press O to open in browser)")
        else:
            self.notice("Web UI is disabled for this owner.")

    def action_open_web(self):
        if self.modal_open():
            return
        if self.web_link:
            webbrowser.open(self.web_link)
            self.notice(f"Opened {self.web_link}")
        else:
            self.notice("Web UI is disabled for this owner.")

    def action_help(self):
        if not self.modal_open():
            self.push_screen(HelpScreen())

    async def action_quit(self):
        if self._marker_sync_timer is not None:
            self._marker_sync_timer.stop()
            self._marker_sync_timer = None
            try:
                if not self.subscription_failed:
                    await asyncio.to_thread(self.client.request, "markers", {"markers": self._marker_payload()})
            except Exception:
                pass
        if self._display_dirty:
            self._save_display()
        if self.record_file is not None:
            self._stop_recording("Recording saved.")
        self.exit()
