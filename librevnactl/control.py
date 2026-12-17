"""Validated operations, C++17 processing pipeline, and USB-owner Controller."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from pathlib import Path
import time

import numpy as np

from . import mathlib
from .config import AppConfig, load_config
from .driver import RawProgress, RawSweep
from .errors import ControlError
from .library import Library, check_name
from .session import SessionStore
from .protocol import (
    DEFAULT_MAX_DWELL_US,
    DEFAULT_MAX_HARMONIC_HZ,
    DEFAULT_MAX_HZ,
    DEFAULT_MAX_IFBW,
    DEFAULT_MIN_IFBW,
    DEFAULT_MAX_POWER_DBM,
    DEFAULT_MIN_POWER_DBM,
    ReferenceSettings,
    SweepSettings,
    format_frequency,
    parse_frequency,
    parse_ifbw,
    parse_power_dbm,
    parse_time_s,
)


@dataclass(frozen=True)
class Op:
    params: frozenset = frozenset()
    local: bool = False
    control: bool = False
    write: bool = False


def _op(params=(), **flags) -> Op:
    return Op(frozenset(params), **flags)


SWEEP_PARAMS = (
    "start", "stop", "center", "span", "points", "ifbw", "power_dbm", "dwell_us",
    "excited_ports", "log_sweep", "suppress_peaks", "fixed_power", "harmonic",
    "averaging", "ref_in", "ref_out_hz", "dut_name",
)


def sweep_snapshot(settings: dict) -> dict:
    """Extract persistable sweep/regime settings for session.json."""
    return {
        "start_hz": settings.get("start_hz"),
        "stop_hz": settings.get("stop_hz"),
        "points": settings.get("points"),
        "ifbw_hz": settings.get("ifbw_hz"),
        "power_dbm": settings.get("power_dbm"),
        "dwell_us": settings.get("dwell_us"),
        "excited_ports": settings.get("excited_ports"),
        "log_sweep": settings.get("log_sweep"),
        "suppress_peaks": settings.get("suppress_peaks"),
        "fixed_power": settings.get("fixed_power"),
        "harmonic": settings.get("harmonic"),
        "averaging": settings.get("averaging"),
        "ref_in": settings.get("ref_in"),
        "ref_out_hz": settings.get("ref_out_hz"),
        "dut_name": settings.get("dut_name", ""),
        "preset": settings.get("preset"),
        "view": settings.get("view"),
    }

CAL_MEAS_TYPES = ("Open", "Short", "Load", "SlidingLoad", "Reflect", "Through", "Line", "Isolation")
CAL_TYPES = ("OSL", "SOLT", "SOLTwithoutRxMatch", "ThroughNormalization", "TRL", "None")
MAX_MEMORIES = 24
MAX_SEGMENTED_POINTS = 50_000

OPERATIONS: dict[str, Op] = {
    # Device-serialized operations
    "status": _op(),
    "info": _op(),
    "sweep": _op((*SWEEP_PARAMS, "raw", "sweeps")),
    "configure": _op(SWEEP_PARAMS, control=True, write=True),
    "preset_apply": _op(("name",), control=True, write=True),
    "apply_config": _op(("path",), control=True, write=True),
    "cal_measure": _op(("type", "port", "port1", "port2", "sweeps", "standard_id", "append", "reverse_standard"), control=True),
    "cal_compute": _op(("type", "ports"), control=True),
    "cal_load": _op(("name", "path", "adopt_sweep"), control=True, write=True),
    "cal_load_json": _op(("json", "source", "adopt_sweep"), control=True, write=True),
    "cal_save": _op(("name", "path", "replace"), control=True),
    "cal_enable": _op(("enabled",), control=True),
    "cal_clear": _op(control=True),
    "cal_calkit_load": _op(("name", "path"), control=True),
    "deembed_set": _op((
        "port1_delay", "port1_dc_loss_db", "port1_loss_db", "port1_ref_freq",
        "port2_delay", "port2_dc_loss_db", "port2_loss_db", "port2_ref_freq",
        "z0_ohm", "reset",
    ), control=True),
    "deembed_autofit": _op(("port", "standard", "sweeps"), control=True),
    "demo_fixture": _op(("fixture",), control=True),
    "stop": _op(control=True),
    # Shared-state local operations (answered immediately without waiting for sweep)
    "describe": _op(local=True),
    "latest": _op(("raw",), local=True),
    "acquire": _op(("running",), local=True, control=True),
    "cal_info": _op(local=True),
    "cal_list": _op(local=True),
    "cal_delete": _op(("name",), local=True, control=True),
    "cal_export_json": _op(local=True),
    "cal_error_terms": _op(local=True),
    "calkit_list": _op(local=True),
    "presets": _op(local=True),
    "preset_save": _op(("name", "description", "replace", "view"), local=True, control=True),
    "preset_delete": _op(("name",), local=True, control=True),
    "memories": _op(local=True),
    "memory_store": _op(("name",), local=True, control=True),
    "memory_get": _op(("name",), local=True),
    "memory_delete": _op(("name",), local=True, control=True),
    "markers": _op(("markers",), local=True, control=True),
    "summary": _op(("source", "threshold_db"), local=True),
    "tdr": _op(("source", "param", "mode", "window", "velocity_factor", "max_distance_m"), local=True),
    "lock": _op(("purpose",), local=True),
    "unlock": _op(local=True),
    "take": _op(("purpose",), local=True),
}

WRITES = frozenset(name for name, op in OPERATIONS.items() if op.write)


def _number(params: dict, name: str, low=None, high=None, *, integer: bool = False):
    value = params.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)) or not math.isfinite(value):
        raise ControlError("invalid_argument", f"{name} must be {'an integer' if integer else 'a finite number'}")
    if (low is not None and value < low) or (high is not None and value > high):
        raise ControlError("invalid_argument", f"{name} must be in {low}..{high}")
    return value


def _bool(params: dict, name: str):
    value = params.get(name)
    if value is not None and type(value) is not bool:
        raise ControlError("invalid_argument", f"{name} must be true or false")
    return value


def _freq(params: dict, name: str) -> int | None:
    if params.get(name) is None:
        return None
    try:
        return parse_frequency(params[name])
    except ValueError as exc:
        raise ControlError("invalid_argument", f"{name}: {exc}") from exc


def validate_request(operation: str, params) -> None:
    spec = OPERATIONS.get(operation)
    if spec is None:
        raise ControlError("invalid_argument", f"unknown operation: {operation}")
    if not isinstance(params, dict) or (params.keys() - spec.params):
        extra = ", ".join(sorted(params.keys() - spec.params)) if isinstance(params, dict) else str(params)
        raise ControlError("invalid_argument", f"unexpected parameters for {operation}: {extra}")

    for fname in ("start", "stop", "center", "span", "port1_ref_freq", "port2_ref_freq"):
        if fname in spec.params:
            _freq(params, fname)
    if "ifbw" in spec.params and params.get("ifbw") is not None:
        try:
            hz = parse_ifbw(params["ifbw"])
        except ValueError as exc:
            raise ControlError("invalid_argument", f"ifbw: {exc}") from exc
        if not DEFAULT_MIN_IFBW <= hz <= DEFAULT_MAX_IFBW:
            raise ControlError("invalid_argument", f"ifbw must be in {DEFAULT_MIN_IFBW}..{DEFAULT_MAX_IFBW} Hz")
    if "power_dbm" in spec.params and params.get("power_dbm") is not None:
        try:
            p = parse_power_dbm(params["power_dbm"])
        except ValueError as exc:
            raise ControlError("invalid_argument", f"power_dbm: {exc}") from exc
        if not DEFAULT_MIN_POWER_DBM <= p <= DEFAULT_MAX_POWER_DBM:
            raise ControlError("invalid_argument", f"power_dbm must be in {DEFAULT_MIN_POWER_DBM}..{DEFAULT_MAX_POWER_DBM}")
    _number(params, "points", 2, MAX_SEGMENTED_POINTS, integer=True)
    _number(params, "dwell_us", 0, DEFAULT_MAX_DWELL_US, integer=True)
    _number(params, "averaging", 1, 64, integer=True)
    _number(params, "sweeps", 1, 32, integer=True)
    for bname in ("log_sweep", "suppress_peaks", "fixed_power", "harmonic", "raw", "enabled",
                  "running", "replace", "append", "reverse_standard", "reset"):
        if bname in spec.params:
            _bool(params, bname)
    if "excited_ports" in spec.params and params.get("excited_ports") is not None:
        ep = params["excited_ports"]
        if not isinstance(ep, list) or not ep or any(p not in (1, 2) for p in ep):
            raise ControlError("invalid_argument", "excited_ports must be a non-empty subset of [1, 2]")
    if "ref_in" in spec.params and params.get("ref_in") is not None:
        if params["ref_in"] not in ("internal", "external", "auto"):
            raise ControlError("invalid_argument", "ref_in must be internal, external or auto")
    if "ref_out_hz" in spec.params and params.get("ref_out_hz") is not None:
        if params["ref_out_hz"] not in (0, 10_000_000, 100_000_000):
            raise ControlError("invalid_argument", "ref_out_hz must be 0, 10000000 or 100000000")
    if "dut_name" in spec.params and params.get("dut_name") is not None:
        dut = params["dut_name"]
        if not isinstance(dut, str):
            raise ControlError("invalid_argument", "dut_name must be a string")
        if len(dut.strip()) > 80:
            raise ControlError("invalid_argument", "dut_name must be at most 80 characters")
        if any(ord(c) < 32 or ord(c) == 127 for c in dut):
            raise ControlError("invalid_argument", "dut_name cannot contain control characters")

    if operation == "configure" and not any(params.get(k) is not None for k in SWEEP_PARAMS):
        raise ControlError("invalid_argument", "provide at least one sweep/regime parameter")
    if operation in ("preset_apply", "preset_save", "preset_delete", "memory_store", "memory_get", "memory_delete"):
        check_name(params.get("name"))
    if operation == "cal_measure":
        if params.get("type") not in CAL_MEAS_TYPES:
            raise ControlError("invalid_argument", f"type must be one of {', '.join(CAL_MEAS_TYPES)}")
    if operation == "cal_compute":
        if params.get("type") not in CAL_TYPES:
            raise ControlError("invalid_argument", f"type must be one of {', '.join(CAL_TYPES)}")
        ports = params.get("ports")
        if ports is not None and (not isinstance(ports, list) or any(p not in (1, 2) for p in ports)):
            raise ControlError("invalid_argument", "ports must be a subset of [1, 2]")
    if operation == "cal_enable" and type(params.get("enabled")) is not bool:
        raise ControlError("invalid_argument", "enabled must be true or false")
    if operation == "acquire" and type(params.get("running")) is not bool:
        raise ControlError("invalid_argument", "running must be true or false")
    if operation == "deembed_set":
        for dk in ("port1_delay", "port2_delay"):
            if params.get(dk) is not None:
                try:
                    parse_time_s(params[dk])
                except ValueError as exc:
                    raise ControlError("invalid_argument", f"{dk}: {exc}") from exc
        _number(params, "port1_dc_loss_db", -50, 50)
        _number(params, "port1_loss_db", -50, 50)
        _number(params, "port2_dc_loss_db", -50, 50)
        _number(params, "port2_loss_db", -50, 50)
        _number(params, "z0_ohm", 1.0, 1000.0)
    if operation == "deembed_autofit":
        _number(params, "port", 1, 2, integer=True)
        if params.get("port") is None:
            raise ControlError("invalid_argument", "port (1 or 2) is required")
        if params.get("standard") not in (None, "open", "short"):
            raise ControlError("invalid_argument", "standard must be open or short")
    if operation == "demo_fixture":
        if params.get("fixture") not in ("dut", "open", "short", "load", "thru", "isolation"):
            raise ControlError("invalid_argument", "fixture must be dut, open, short, load, thru or isolation")
    if operation == "tdr":
        if params.get("param") not in (None, "s11", "s22", "s21", "s12"):
            raise ControlError("invalid_argument", "param must be s11, s22, s21 or s12")
        if params.get("mode") not in (None, "auto", "lowpass_step", "lowpass_impulse", "bandpass"):
            raise ControlError("invalid_argument", "mode must be auto, lowpass_step, lowpass_impulse or bandpass")
        if params.get("window") not in (None, "rectangular", "none", "hamming", "hann", "blackman", "gaussian", "kaiser"):
            raise ControlError("invalid_argument", "invalid window type")
        _number(params, "velocity_factor", 0.1, 1.0)
        _number(params, "max_distance_m", 0.01, 10000)
    if operation == "summary":
        _number(params, "threshold_db", -120, 0)
    if operation == "lock" and not params.get("purpose"):
        raise ControlError("invalid_argument", "purpose is required when locking control")
    if operation == "markers":
        markers = params.get("markers")
        if not isinstance(markers, list) or len(markers) > 8:
            raise ControlError("invalid_argument", "markers must be a list of at most 8")
        for m in markers:
            if not isinstance(m, dict) or m.keys() - {"id", "frequency_hz", "label"}:
                raise ControlError("invalid_argument", "each marker needs id 1..8, frequency_hz and optional label")
            if type(m.get("id")) is not int or not 1 <= m["id"] <= 8:
                raise ControlError("invalid_argument", "marker id must be 1..8")
            _number(m, "frequency_hz", 0, 2e10)
            if m.get("frequency_hz") is None:
                raise ControlError("invalid_argument", "marker frequency_hz is required")


def resolve_range(params: dict, current: dict) -> tuple[int, int] | None:
    start, stop = _freq(params, "start"), _freq(params, "stop")
    center, span = _freq(params, "center"), _freq(params, "span")
    if (start is not None or stop is not None) and (center is not None or span is not None):
        raise ControlError("invalid_argument", "use start/stop or center/span, not both")
    if center is not None or span is not None:
        old_center = (current["start_hz"] + current["stop_hz"]) / 2.0
        old_span = current["stop_hz"] - current["start_hz"]
        center = old_center if center is None else center
        span = old_span if span is None else span
        if span <= 0:
            raise ControlError("invalid_argument", "span must be positive")
        start, stop = round(center - span / 2.0), round(center + span / 2.0)
    if start is None and stop is None:
        return None
    start = current["start_hz"] if start is None else start
    stop = current["stop_hz"] if stop is None else stop
    if not start < stop:
        raise ControlError("invalid_argument", "start must be below stop")
    return int(start), int(stop)


def describe_change(operation: str, params: dict) -> str:
    if operation in ("configure", "sweep"):
        parts = []
        for k in ("start", "stop", "center", "span"):
            if params.get(k) is not None:
                parts.append(f"{k}={format_frequency(parse_frequency(params[k]), unit=True)}")
        for k in ("points", "ifbw", "power_dbm", "averaging", "excited_ports", "ref_in", "harmonic"):
            if params.get(k) is not None:
                parts.append(f"{k}={params[k]}")
        if params.get("dut_name") is not None:
            dut = params["dut_name"].strip()
            parts.append(f"dut={dut!r}" if dut else "dut=(cleared)")
        return f"{operation} " + " ".join(parts)
    if operation == "markers":
        ms = params.get("markers") or []
        return "markers " + ", ".join(f"M{m['id']} {format_frequency(m['frequency_hz'], unit=True)}" for m in ms) if ms else "markers cleared"
    shown = {k: v for k, v in params.items() if k not in ("json",)}
    return f"{operation} " + " ".join(f"{k}={v}" for k, v in shown.items()) if shown else operation


class ProcessingPipeline:
    """Owns compiled C++17 NativeCalibration, rolling complex averaging, and de-embedding."""

    def __init__(self) -> None:
        self.cal = mathlib.NativeCalibration()
        self.cal_enabled = False
        self.cal_source: str | None = None
        self.calkit_source: str | None = None
        self.deembed = {
            "port1": {"delay_s": 0.0, "dc_loss_db": 0.0, "loss_db": 0.0, "ref_freq_hz": 0.0},
            "port2": {"delay_s": 0.0, "dc_loss_db": 0.0, "loss_db": 0.0, "ref_freq_hz": 0.0},
            "z0_ohm": 50.0,
        }
        self._avg_grid: tuple | None = None
        self._avg_depth: int = 1
        self._avg_buf: deque[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = deque()

    def reset_averaging(self) -> None:
        self._avg_buf.clear()
        self._avg_grid = None

    def cal_state(self, frequencies: np.ndarray | None = None) -> dict:
        info = self.cal.info()
        interp = "none"
        if self.cal_enabled and info.get("active") and frequencies is not None and len(frequencies):
            interp = self.cal.interpolation_status(frequencies)
        return {
            "enabled": self.cal_enabled,
            "active": bool(info.get("active")),
            "source": self.cal_source,
            "calkit_source": self.calkit_source,
            "type": info.get("type", "None"),
            "ports": info.get("ports", []),
            "interpolation": interp,
            "info": info,
        }

    def _apply_corrections(
        self,
        f: np.ndarray,
        s11: np.ndarray,
        s21: np.ndarray,
        s12: np.ndarray,
        s22: np.ndarray,
        *,
        apply_cal: bool,
        apply_deembed: bool,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]:
        interp = "none"
        if apply_cal and self.cal_enabled and self.cal.info().get("active"):
            s11, s21, s12, s22, interp = self.cal.correct_2port(f, s11, s21, s12, s22)

        if apply_deembed:
            for port_idx, key in ((1, "port1"), (2, "port2")):
                pe = self.deembed[key]
                if pe["delay_s"] != 0.0 or pe["dc_loss_db"] != 0.0 or pe["loss_db"] != 0.0:
                    s11, s21, s12, s22 = mathlib.apply_port_extension_2port(
                        port_idx, pe["delay_s"], pe["dc_loss_db"], pe["loss_db"], pe["ref_freq_hz"],
                        f, s11, s21, s12, s22,
                    )
            z0 = float(self.deembed.get("z0_ohm", 50.0))
            if abs(z0 - 50.0) > 1e-9:
                s11, s21, s12, s22 = mathlib.renormalize_impedance_2port(50.0, z0, s11, s21, s12, s22)
        return s11, s21, s12, s22, interp

    def process_chunk(
        self,
        chunk: RawProgress,
        *,
        averaging: int = 1,
        apply_cal: bool = True,
        apply_deembed: bool = True,
    ) -> dict:
        """Apply rolling average preview, calibration, and de-embedding to a progressive point slice."""
        f = chunk.frequencies_hz
        s11, s21, s12, s22 = chunk.s11, chunk.s21, chunk.s12, chunk.s22
        lo = chunk.offset
        hi = lo + len(f)
        if averaging > 1 and self._avg_buf:
            grid_key = (chunk.total_points, float(chunk.start_hz), float(chunk.stop_hz), tuple(chunk.excited_ports))
            if self._avg_grid == grid_key and self._avg_depth == averaging:
                prev = list(self._avg_buf)[-(averaging - 1) :]
                if prev and hi <= len(prev[0][0]):
                    k = float(len(prev) + 1)
                    s11 = (sum(x[0][lo:hi] for x in prev) + s11) / k
                    s21 = (sum(x[1][lo:hi] for x in prev) + s21) / k
                    s12 = (sum(x[2][lo:hi] for x in prev) + s12) / k
                    s22 = (sum(x[3][lo:hi] for x in prev) + s22) / k
        s11, s21, s12, s22, interp = self._apply_corrections(
            f, s11, s21, s12, s22, apply_cal=apply_cal, apply_deembed=apply_deembed
        )
        return {
            "start_hz": float(chunk.start_hz),
            "stop_hz": float(chunk.stop_hz),
            "points": int(chunk.total_points),
            "offset": int(lo),
            "cursor_index": int(hi - 1),
            "cursor_hz": float(f[-1]),
            "log_sweep": bool(chunk.log_sweep),
            "frequencies_hz": [float(x) for x in f],
            "s11": mathlib.as_pairs(s11, 8),
            "s21": mathlib.as_pairs(s21, 8),
            "s12": mathlib.as_pairs(s12, 8),
            "s22": mathlib.as_pairs(s22, 8),
            "cal_interpolation": interp,
            "z0_ohm": float(self.deembed.get("z0_ohm", 50.0)),
        }

    def process(self, raw: RawSweep, *, averaging: int = 1, apply_cal: bool = True,
                apply_deembed: bool = True, use_rolling_avg: bool = True) -> tuple[dict, dict]:
        f = raw.frequencies_hz
        s11, s21, s12, s22 = raw.s11, raw.s21, raw.s12, raw.s22

        raw_dict = {
            "start_hz": float(f[0]),
            "stop_hz": float(f[-1]),
            "points": int(len(f)),
            "frequencies_hz": [float(x) for x in f],
            "s11": mathlib.as_pairs(s11, 8),
            "s21": mathlib.as_pairs(s21, 8),
            "s12": mathlib.as_pairs(s12, 8),
            "s22": mathlib.as_pairs(s22, 8),
            "power_dbm": raw.power_dbm,
            "excited_ports": list(raw.excited_ports),
            "duration_s": raw.duration_s,
            "raw": True,
        }

        if use_rolling_avg and averaging > 1:
            grid_key = (len(f), float(f[0]), float(f[-1]), tuple(raw.excited_ports))
            if self._avg_grid != grid_key or self._avg_depth != averaging:
                self._avg_buf.clear()
                self._avg_grid = grid_key
                self._avg_depth = averaging
            self._avg_buf.append((s11, s21, s12, s22))
            while len(self._avg_buf) > averaging:
                self._avg_buf.popleft()
            n_acc = len(self._avg_buf)
            s11 = np.mean([x[0] for x in self._avg_buf], axis=0)
            s21 = np.mean([x[1] for x in self._avg_buf], axis=0)
            s12 = np.mean([x[2] for x in self._avg_buf], axis=0)
            s22 = np.mean([x[3] for x in self._avg_buf], axis=0)
        else:
            n_acc = 1

        s11, s21, s12, s22, interp = self._apply_corrections(
            f, s11, s21, s12, s22, apply_cal=apply_cal, apply_deembed=apply_deembed
        )

        processed = {
            "start_hz": float(f[0]),
            "stop_hz": float(f[-1]),
            "points": int(len(f)),
            "frequencies_hz": [float(x) for x in f],
            "s11": mathlib.as_pairs(s11, 8),
            "s21": mathlib.as_pairs(s21, 8),
            "s12": mathlib.as_pairs(s12, 8),
            "s22": mathlib.as_pairs(s22, 8),
            "power_dbm": raw.power_dbm,
            "excited_ports": list(raw.excited_ports),
            "duration_s": raw.duration_s,
            "averaging_count": n_acc,
            "averaging_target": averaging,
            "cal_interpolation": interp,
            "z0_ohm": float(self.deembed.get("z0_ohm", 50.0)),
            "raw": False,
        }
        return processed, raw_dict


class Controller:
    """Executes validated device & math operations on the single USB-owner thread."""

    def __init__(
        self,
        device,
        store,
        library: Library,
        pipeline: ProcessingPipeline | None = None,
        session: SessionStore | None = None,
    ):
        self.device = device
        self.store = store
        self.library = library
        self.pipeline = pipeline or ProcessingPipeline()
        self.session = session or SessionStore(enabled=False)
        self._auto_cal_path: Path | None = None
        self._hw_configured = False

    def _persist_state(self, *, save_cal_blob: bool = False) -> None:
        if not self.session.enabled:
            return
        sweep_snap = sweep_snapshot(self.store.settings)
        cal_source = self.pipeline.cal_source
        cal_active = bool(self.pipeline.cal.info().get("active"))
        cal_file: str | None = None
        if cal_active:
            if not save_cal_blob and cal_source and Path(cal_source).is_file():
                cal_file = cal_source
                self._auto_cal_path = None
            elif not save_cal_blob and self._auto_cal_path is not None and self._auto_cal_path.is_file():
                cal_file = str(self._auto_cal_path)
            else:
                saved = self.session.save_auto_cal(self.pipeline.cal.to_json(indent=1))
                self._auto_cal_path = saved
                if saved is not None:
                    cal_file = str(saved)
        else:
            self._auto_cal_path = None
        cal_snap = {
            "enabled": bool(self.pipeline.cal_enabled),
            "file": cal_file,
            "calkit": self.pipeline.calkit_source,
        }
        self.session.save_sections(
            sweep=sweep_snap,
            calibration=cal_snap,
            deembedding=self.pipeline.deembed,
            markers=list(self.store.markers),
            acquiring=bool(self.store.acquiring),
        )

    def _limits(self) -> dict:
        return (self.store.device or {}).get("limits") or {
            "min_hz": 0, "max_hz": DEFAULT_MAX_HZ, "max_harmonic_hz": DEFAULT_MAX_HARMONIC_HZ,
            "min_ifbw_hz": DEFAULT_MIN_IFBW, "max_ifbw_hz": DEFAULT_MAX_IFBW,
            "max_points": 4501, "min_power_dbm": DEFAULT_MIN_POWER_DBM,
            "max_power_dbm": DEFAULT_MAX_POWER_DBM, "max_dwell_us": DEFAULT_MAX_DWELL_US,
        }

    def _current_sweep_settings(self, overrides: dict | None = None, *, standby: bool = False) -> SweepSettings:
        s = {**self.store.settings, **(overrides or {})}
        limits = self._limits()
        max_f = limits["max_harmonic_hz"] if s.get("harmonic") else limits["max_hz"]
        f0 = int(s["start_hz"])
        f1 = int(s["stop_hz"])
        if f0 < limits["min_hz"] or f1 > max_f or not f0 < f1:
            raise ControlError(
                "invalid_argument",
                f"frequency range {format_frequency(f0, unit=True)}..{format_frequency(f1, unit=True)} "
                f"exceeds limits ({format_frequency(limits['min_hz'], unit=True)}..{format_frequency(max_f, unit=True)})"
                + ("" if s.get("harmonic") else "; pass harmonic=true for >6 GHz"),
            )
        return SweepSettings(
            f_start=f0,
            f_stop=f1,
            points=int(s["points"]),
            if_bandwidth=int(s["ifbw_hz"]),
            power_dbm=float(s["power_dbm"]),
            standby=standby,
            suppress_peaks=bool(s.get("suppress_peaks", True)),
            fixed_power=bool(s.get("fixed_power", True)),
            log_sweep=bool(s.get("log_sweep", False)),
            excited_ports=tuple(int(p) for p in s.get("excited_ports", [1, 2])),
            dwell_time_us=int(s.get("dwell_us", 0)),
        )

    def apply_startup_config(self, app_config: AppConfig | None) -> None:
        """Apply global config.toml, restored previous session state, and explicit CLI overrides."""
        serial = (self.store.device or {}).get("serial") or ""
        if serial:
            self.pipeline.cal.set_device_serial(serial)
        if app_config is None:
            if not self.session.enabled:
                self.store.update_calibration(self.pipeline.cal_state())
                return
            app_config = AppConfig()

        # Load saved previous session unless --fresh / persist_state=false / explicit --config FILE
        should_restore = bool(
            self.session.enabled
            and app_config.persist_state
            and app_config.restore_state
            and not app_config.explicit_config
        )
        saved = self.session.load() if should_restore else {}

        # 1. Calkit preload: explicit --calkit -> saved session calkit -> global config [calibration].calkit
        calkit_to_load: Path | None = None
        calkit_from_saved = False
        if app_config.explicit_calkit and app_config.calibration.calkit is not None:
            calkit_to_load = app_config.calibration.calkit
        elif isinstance(saved.get("calibration"), dict) and saved["calibration"].get("calkit"):
            cand = Path(str(saved["calibration"]["calkit"]))
            if cand.is_file():
                calkit_to_load = cand
                calkit_from_saved = True
        if calkit_to_load is None and app_config.calibration.calkit is not None:
            calkit_to_load = app_config.calibration.calkit
        if calkit_to_load is not None:
            try:
                ck_path = self.library.resolve_calkit_path(calkit_to_load)
                self.pipeline.cal.set_calkit(ck_path.read_text(encoding="utf-8"))
                self.pipeline.calkit_source = str(ck_path)
            except (OSError, ControlError, ValueError):
                if not calkit_from_saved:
                    raise

        # 2. Global config baseline (preset + [sweep] + [deembedding])
        preset_applied = False
        loaded_preset: dict | None = None
        if app_config.display.preset:
            loaded_preset = self.library.preset(app_config.display.preset)
            sw = loaded_preset.get("sweep") or {}
            preset_updates = {
                **{k: v for k, v in sw.items() if k in self.store.settings},
                "preset": app_config.display.preset,
                "view": loaded_preset.get("view") or self.store.settings.get("view"),
            }
            if loaded_preset.get("averaging") is not None:
                preset_updates["averaging"] = int(loaded_preset["averaging"])
            self.store.update_settings(preset_updates)
            preset_applied = True
        else:
            view = dict(self.store.settings.get("view") or {})
            view["charts"] = list(app_config.display.charts)
            view["threshold_db"] = app_config.display.threshold_db
            self.store.update_settings({"view": view})

        sw_cfg = app_config.sweep
        updates: dict = {}
        if sw_cfg.has_range:
            rng = resolve_range(
                {"start": sw_cfg.start_hz, "stop": sw_cfg.stop_hz, "center": sw_cfg.center_hz, "span": sw_cfg.span_hz},
                self.store.settings,
            )
            if rng:
                updates["start_hz"], updates["stop_hz"] = rng
        for attr, key in (
            ("points", "points"), ("ifbw_hz", "ifbw_hz"), ("power_dbm", "power_dbm"),
            ("dwell_us", "dwell_us"), ("log_sweep", "log_sweep"), ("suppress_peaks", "suppress_peaks"),
            ("fixed_power", "fixed_power"), ("harmonic", "harmonic"), ("averaging", "averaging"),
            ("ref_in", "ref_in"), ("ref_out_hz", "ref_out_hz"),
        ):
            val = getattr(sw_cfg, attr)
            if val is not None:
                updates[key] = val
        if sw_cfg.excited_ports is not None:
            updates["excited_ports"] = list(sw_cfg.excited_ports)
        if updates:
            updates["preset"] = None if sw_cfg.has_range else self.store.settings.get("preset")
            self.store.update_settings(updates)

        de = app_config.deembedding
        self.pipeline.deembed = {
            "port1": {
                "delay_s": de.port1_delay_s, "dc_loss_db": de.port1_dc_loss_db,
                "loss_db": de.port1_loss_db, "ref_freq_hz": de.port1_ref_freq_hz,
            },
            "port2": {
                "delay_s": de.port2_delay_s, "dc_loss_db": de.port2_dc_loss_db,
                "loss_db": de.port2_loss_db, "ref_freq_hz": de.port2_ref_freq_hz,
            },
            "z0_ohm": de.z0_ohm,
        }

        # 3. Restore preserved previous session (layered over global config baseline, unless overridden by CLI)
        restored_sweep = False
        if isinstance(saved.get("sweep"), dict) and not app_config.explicit_preset:
            sw_saved: dict = {}
            for k, v in saved["sweep"].items():
                if k not in self.store.settings:
                    continue
                if k == "preset":
                    sw_saved["preset"] = v
                elif k == "view":
                    if isinstance(v, dict):
                        sw_saved["view"] = v
                elif v is not None:
                    sw_saved[k] = v
            if sw_saved:
                self.store.update_settings(sw_saved)
                restored_sweep = True
        if isinstance(saved.get("deembedding"), dict):
            de_s = saved["deembedding"]
            for pkey in ("port1", "port2"):
                if isinstance(de_s.get(pkey), dict):
                    self.pipeline.deembed[pkey].update(de_s[pkey])
            if isinstance(de_s.get("z0_ohm"), (int, float)):
                self.pipeline.deembed["z0_ohm"] = float(de_s["z0_ohm"])
        if loaded_preset and isinstance(loaded_preset.get("deembedding"), dict) and (app_config.explicit_preset or not saved.get("deembedding")):
            de_p = loaded_preset["deembedding"]
            for pkey in ("port1", "port2"):
                if isinstance(de_p.get(pkey), dict):
                    self.pipeline.deembed[pkey].update(de_p[pkey])
            if isinstance(de_p.get("z0_ohm"), (int, float)):
                self.pipeline.deembed["z0_ohm"] = float(de_p["z0_ohm"])
        if isinstance(saved.get("markers"), list):
            restored_markers = []
            for m in saved["markers"]:
                if (
                    isinstance(m, dict)
                    and type(m.get("id")) is int
                    and 1 <= m["id"] <= 8
                    and isinstance(m.get("frequency_hz"), (int, float))
                    and math.isfinite(m["frequency_hz"])
                ):
                    restored_markers.append({
                        "id": m["id"],
                        "frequency_hz": float(m["frequency_hz"]),
                        "label": m.get("label"),
                    })
            with self.store.lock:
                self.store.markers = sorted(restored_markers, key=lambda item: item["id"])
        if type(saved.get("acquiring")) is bool:
            self.store.set_acquiring(saved["acquiring"])

        # 4. Calibration: explicit CLI --cal wins -> else saved session cal -> else global config [calibration]
        cal_file_to_load: Path | None = None
        cal_enabled_target = app_config.calibration.enabled
        from_saved_cal = False
        if app_config.explicit_cal and app_config.calibration.file is not None:
            cal_file_to_load = app_config.calibration.file
        elif app_config.explicit_preset and loaded_preset and isinstance(loaded_preset.get("calibration"), dict) and loaded_preset["calibration"].get("file"):
            cand = Path(str(loaded_preset["calibration"]["file"]))
            if cand.is_file():
                cal_file_to_load = cand
                cal_enabled_target = bool(loaded_preset["calibration"].get("enabled", True))
                from_saved_cal = True
        elif isinstance(saved.get("calibration"), dict):
            from_saved_cal = True
            sc = saved["calibration"]
            if sc.get("file"):
                cand = Path(str(sc["file"]))
                if cand.is_file():
                    cal_file_to_load = cand
                    cal_enabled_target = bool(sc.get("enabled", True))
                else:
                    cal_enabled_target = False
            else:
                cal_enabled_target = False
        if cal_file_to_load is None and not from_saved_cal and app_config.calibration.file is not None:
            cal_file_to_load = app_config.calibration.file

        if cal_file_to_load is not None:
            try:
                cal_path = self.library.resolve_cal_path(cal_file_to_load)
                info = self.pipeline.cal.load_file(cal_path)
                self.pipeline.cal_source = str(cal_path)
                self.pipeline.cal_enabled = bool(cal_enabled_target and info.get("active"))
                adopt_mode = app_config.calibration.adopt_sweep
                should_adopt = (
                    (not from_saved_cal)
                    and (
                        adopt_mode == "always"
                        or (adopt_mode == "auto" and not preset_applied and not sw_cfg.has_range and not restored_sweep)
                        or (app_config.explicit_cal and adopt_mode == "auto" and not app_config.explicit_preset)
                    )
                )
                if should_adopt and info.get("active") and info.get("start_hz") is not None:
                    adopt_updates = {
                        "start_hz": int(round(info["start_hz"])),
                        "stop_hz": int(round(info["stop_hz"])),
                        "points": int(info["points"]),
                        "log_sweep": bool(info.get("is_log", False)),
                    }
                    if info.get("ports"):
                        adopt_updates["excited_ports"] = [int(p) for p in info["ports"]]
                    if adopt_updates["stop_hz"] > self._limits()["max_hz"]:
                        adopt_updates["harmonic"] = True
                    self.store.update_settings(adopt_updates)
            except (OSError, ControlError, ValueError):
                if not from_saved_cal:
                    raise

        self.store.update_deembedding(self.pipeline.deembed)
        self.store.update_calibration(self.pipeline.cal_state())

        # 5. Apply non-default reference clock if configured
        ref_in = self.store.settings.get("ref_in", "internal")
        ref_out = self.store.settings.get("ref_out_hz", 0)
        if ref_in != "internal" or ref_out != 0:
            self.device.set_reference(ReferenceSettings(ref_in=ref_in, ref_out_hz=ref_out))

        # Persist if explicit startup overrides were supplied
        if (
            app_config.explicit_config
            or app_config.explicit_cal
            or app_config.explicit_calkit
            or app_config.explicit_preset
        ):
            self._persist_state()

    def acquire_one(self, *, abort_check=None) -> dict | None:
        """Perform one live acquisition sweep (emitting progressive chunks), update store, and return sweep."""
        settings = self._current_sweep_settings(standby=True)
        avg = int(self.store.settings.get("averaging", 1))
        want_progress = self.store.bus.wants("progress")

        def _on_progress(chunk: RawProgress) -> None:
            if not self.store.bus.wants("progress"):
                return
            payload = self.pipeline.process_chunk(chunk, averaging=avg, apply_cal=True, apply_deembed=True)
            payload["sample_monotonic"] = time.monotonic()
            self.store.emit_progress(payload)

        raw = self.device.sweep_once(
            settings,
            on_progress=_on_progress if want_progress else None,
            abort_check=abort_check,
        )
        if raw is None:
            return None
        self._hw_configured = True
        if getattr(self.device, "device_status", None) is not None:
            self.store.update_hardware_status(self.device.device_status.as_dict())
        processed, raw_dict = self.pipeline.process(raw, averaging=avg, apply_cal=True, apply_deembed=True)
        return self.store.add_sweep(processed, raw_sweep=raw_dict)

    def refresh_status(self) -> dict:
        st = self.device.status()
        self.store.update_hardware_status(st)
        return st

    def _measure_averaged_raw(self, settings: SweepSettings, sweeps: int = 1) -> RawSweep:
        acc_11 = acc_21 = acc_12 = acc_22 = None
        freqs = None
        total_dur = 0.0
        for _ in range(max(1, sweeps)):
            raw = self.device.sweep_once(settings)
            total_dur += raw.duration_s
            if freqs is None:
                freqs = raw.frequencies_hz
                acc_11 = raw.s11.copy()
                acc_21 = raw.s21.copy()
                acc_12 = raw.s12.copy()
                acc_22 = raw.s22.copy()
            else:
                acc_11 += raw.s11
                acc_21 += raw.s21
                acc_12 += raw.s12
                acc_22 += raw.s22
        assert freqs is not None
        n = float(max(1, sweeps))
        return RawSweep(
            frequencies_hz=freqs,
            s11=acc_11 / n,
            s21=acc_21 / n,
            s12=acc_12 / n,
            s22=acc_22 / n,
            duration_s=total_dur,
            power_dbm=settings.power_dbm,
            excited_ports=settings.excited_ports,
        )

    def execute(self, operation: str, params: dict) -> dict:
        if operation == "info":
            info = self.device.info()
            self.store.update_device(info)
            return info

        if operation == "status":
            self.refresh_status()
            return self.store.report()

        if operation == "configure":
            return self._configure(params)

        if operation == "sweep":
            return self._one_off_sweep(params)

        if operation == "preset_apply":
            preset = self.library.preset(params["name"])
            sw = preset.get("sweep") or {}
            cfg_params = {}
            if "start_hz" in sw:
                cfg_params["start"] = sw["start_hz"]
            if "stop_hz" in sw:
                cfg_params["stop"] = sw["stop_hz"]
            for src_k, dst_k in (
                ("points", "points"), ("ifbw_hz", "ifbw"), ("power_dbm", "power_dbm"),
                ("dwell_us", "dwell_us"), ("excited_ports", "excited_ports"),
                ("log_sweep", "log_sweep"), ("suppress_peaks", "suppress_peaks"),
                ("fixed_power", "fixed_power"), ("harmonic", "harmonic"),
                ("averaging", "averaging"), ("ref_in", "ref_in"), ("ref_out_hz", "ref_out_hz"),
            ):
                if src_k in sw:
                    cfg_params[dst_k] = sw[src_k]
            if preset.get("averaging") is not None:
                cfg_params["averaging"] = preset["averaging"]
            if cfg_params:
                self._configure(cfg_params)
            if isinstance(preset.get("deembedding"), dict):
                de = preset["deembedding"]
                for pkey in ("port1", "port2"):
                    if isinstance(de.get(pkey), dict):
                        self.pipeline.deembed[pkey].update(de[pkey])
                if isinstance(de.get("z0_ohm"), (int, float)):
                    self.pipeline.deembed["z0_ohm"] = float(de["z0_ohm"])
                self.store.update_deembedding(self.pipeline.deembed)
            cal_p = preset.get("calibration")
            if isinstance(cal_p, dict) and cal_p.get("file"):
                try:
                    cal_path = self.library.resolve_cal_path(cal_p["file"])
                    info = self.pipeline.cal.load_file(cal_path)
                    self.pipeline.cal_source = str(cal_path)
                    self.pipeline.cal_enabled = bool(cal_p.get("enabled", True) and info.get("active"))
                    self._auto_cal_path = None
                    self.store.update_calibration(self.pipeline.cal_state())
                except (OSError, ControlError, ValueError):
                    pass
            self.store.update_settings({"preset": params["name"], "view": preset.get("view") or self.store.settings.get("view")})
            self._persist_state()
            return self.store.report()

        if operation == "apply_config":
            app_cfg = load_config(Path(params["path"]))
            self.apply_startup_config(app_cfg)
            self.pipeline.reset_averaging()
            self._persist_state()
            return self.store.report()

        if operation == "cal_measure":
            return self._cal_measure(params)

        if operation == "cal_compute":
            ports = params.get("ports") or list(self.store.settings.get("excited_ports", [1, 2]))
            info = self.pipeline.cal.compute(params["type"], ports)
            self.pipeline.cal_source = None
            self.pipeline.cal_enabled = bool(info.get("active"))
            self.store.update_calibration(self.pipeline.cal_state())
            self._persist_state(save_cal_blob=True)
            return self.store.calibration

        if operation == "cal_load":
            target = params.get("path") or params.get("name")
            if not target:
                raise ControlError("invalid_argument", "provide name or path")
            cal_path = self.library.resolve_cal_path(target)
            res = self._load_cal_text(cal_path.read_text(encoding="utf-8"), str(cal_path),
                                      adopt=bool(params.get("adopt_sweep", False)))
            self._persist_state()
            return res

        if operation == "cal_load_json":
            res = self._load_cal_text(params["json"], params.get("source") or "uploaded.cal",
                                      adopt=bool(params.get("adopt_sweep", False)))
            self._persist_state(save_cal_blob=True)
            return res

        if operation == "cal_save":
            target = params.get("path") or params.get("name")
            if not target:
                raise ControlError("invalid_argument", "provide name or path")
            serial = (self.store.device or {}).get("serial") or ""
            if serial:
                self.pipeline.cal.set_device_serial(serial)
            dest = self.library.save_cal_json(target, self.pipeline.cal.to_json(indent=1),
                                              replace=bool(params.get("replace", False)))
            self.pipeline.cal_source = str(dest)
            self.store.update_calibration(self.pipeline.cal_state())
            self._persist_state()
            return {"saved": str(dest), "calibration": self.store.calibration}

        if operation == "cal_enable":
            if params["enabled"] and not self.pipeline.cal.info().get("active"):
                raise ControlError("incomplete", "no computed calibration to enable; load or compute one first")
            self.pipeline.cal_enabled = params["enabled"]
            self.store.update_calibration(self.pipeline.cal_state())
            self._persist_state()
            return self.store.calibration

        if operation == "cal_clear":
            self.pipeline.cal.clear()
            self.pipeline.cal_enabled = False
            self.pipeline.cal_source = None
            self._auto_cal_path = None
            self.store.update_calibration(self.pipeline.cal_state())
            self._persist_state()
            return self.store.calibration

        if operation == "cal_calkit_load":
            target = params.get("path") or params.get("name")
            if not target:
                raise ControlError("invalid_argument", "provide name or path")
            ck_path = self.library.resolve_calkit_path(target)
            self.pipeline.cal.set_calkit(ck_path.read_text(encoding="utf-8"))
            self.pipeline.calkit_source = str(ck_path)
            self.store.update_calibration(self.pipeline.cal_state())
            self._persist_state()
            return self.pipeline.cal.get_calkit()

        if operation == "deembed_set":
            if params.get("reset"):
                self.pipeline.deembed = {
                    "port1": {"delay_s": 0.0, "dc_loss_db": 0.0, "loss_db": 0.0, "ref_freq_hz": 0.0},
                    "port2": {"delay_s": 0.0, "dc_loss_db": 0.0, "loss_db": 0.0, "ref_freq_hz": 0.0},
                    "z0_ohm": 50.0,
                }
            else:
                for p in ("port1", "port2"):
                    if params.get(f"{p}_delay") is not None:
                        self.pipeline.deembed[p]["delay_s"] = parse_time_s(params[f"{p}_delay"])
                    if params.get(f"{p}_dc_loss_db") is not None:
                        self.pipeline.deembed[p]["dc_loss_db"] = float(params[f"{p}_dc_loss_db"])
                    if params.get(f"{p}_loss_db") is not None:
                        self.pipeline.deembed[p]["loss_db"] = float(params[f"{p}_loss_db"])
                    if params.get(f"{p}_ref_freq") is not None:
                        self.pipeline.deembed[p]["ref_freq_hz"] = float(parse_frequency(params[f"{p}_ref_freq"]))
                if params.get("z0_ohm") is not None:
                    self.pipeline.deembed["z0_ohm"] = float(params["z0_ohm"])
            self.store.update_deembedding(self.pipeline.deembed)
            self._persist_state()
            return self.store.deembedding

        if operation == "deembed_autofit":
            port = int(params["port"])
            sweeps = int(params.get("sweeps") or 3)
            settings = self._current_sweep_settings({"excited_ports": [port]}, standby=True)
            raw = self._measure_averaged_raw(settings, sweeps)
            # Apply active calibration first, without existing port extension
            f = raw.frequencies_hz
            s11, s21, s12, s22 = raw.s11, raw.s21, raw.s12, raw.s22
            if self.pipeline.cal_enabled and self.pipeline.cal.info().get("active"):
                s11, s21, s12, s22, _ = self.pipeline.cal.correct_2port(f, s11, s21, s12, s22)
            refl = s11 if port == 1 else s22
            if params.get("standard") == "short":
                refl = -refl
            fit = mathlib.autofit_port_extension(f, refl)
            self.pipeline.deembed[f"port{port}"] = fit
            self.store.update_deembedding(self.pipeline.deembed)
            self._persist_state()
            return {"port": port, "fit": fit, "deembedding": self.store.deembedding}

        if operation == "demo_fixture":
            if not hasattr(self.device, "fixture"):
                raise ControlError("unsupported", "demo_fixture is only available in --demo mode")
            self.device.fixture = params["fixture"]
            self.pipeline.reset_averaging()
            return {"fixture": self.device.fixture}

        raise ControlError("invalid_argument", f"unhandled operation: {operation}")

    def _configure(self, params: dict) -> dict:
        new_settings = dict(self.store.settings)
        rng = resolve_range(params, new_settings)
        if rng is not None:
            new_settings["start_hz"], new_settings["stop_hz"] = rng
            new_settings["preset"] = None
        if params.get("points") is not None:
            new_settings["points"] = int(params["points"])
        if params.get("ifbw") is not None:
            new_settings["ifbw_hz"] = parse_ifbw(params["ifbw"])
        if params.get("power_dbm") is not None:
            new_settings["power_dbm"] = parse_power_dbm(params["power_dbm"])
        if params.get("dwell_us") is not None:
            new_settings["dwell_us"] = int(params["dwell_us"])
        if params.get("excited_ports") is not None:
            new_settings["excited_ports"] = sorted(set(int(p) for p in params["excited_ports"]))
        for k in ("log_sweep", "suppress_peaks", "fixed_power", "harmonic"):
            if params.get(k) is not None:
                new_settings[k] = bool(params[k])
        if params.get("averaging") is not None:
            new_settings["averaging"] = int(params["averaging"])
        if params.get("dut_name") is not None:
            new_settings["dut_name"] = params["dut_name"].strip()

        # If only metadata (dut_name) was changed, no need to touch FPGA or reset averaging
        if set(params.keys()) == {"dut_name"}:
            self.store.update_settings({"dut_name": new_settings["dut_name"]})
            self._persist_state()
            return self.store.report()

        # Validate sweep limits before touching hardware
        sw_cfg = self._current_sweep_settings(new_settings, standby=True)

        # Reference clock changes require Idle first
        ref_changed = False
        if params.get("ref_in") is not None and params["ref_in"] != new_settings.get("ref_in"):
            new_settings["ref_in"] = params["ref_in"]
            ref_changed = True
        if params.get("ref_out_hz") is not None and params["ref_out_hz"] != new_settings.get("ref_out_hz"):
            new_settings["ref_out_hz"] = int(params["ref_out_hz"])
            ref_changed = True
        if ref_changed:
            self.device.set_reference(
                ReferenceSettings(ref_in=new_settings["ref_in"], ref_out_hz=new_settings["ref_out_hz"])
            )

        self.store.update_settings(new_settings)
        self.pipeline.reset_averaging()
        # Pre-upload FPGA settings if within single hardware sweep
        if sw_cfg.points <= self._limits()["max_points"]:
            self.device.configure_sweep(sw_cfg)
            self._hw_configured = True
        self._persist_state()
        return self.store.report()

    def _one_off_sweep(self, params: dict) -> dict:
        merged = dict(self.store.settings)
        rng = resolve_range(params, merged)
        if rng is not None:
            merged["start_hz"], merged["stop_hz"] = rng
        if params.get("points") is not None:
            merged["points"] = int(params["points"])
        if params.get("ifbw") is not None:
            merged["ifbw_hz"] = parse_ifbw(params["ifbw"])
        if params.get("power_dbm") is not None:
            merged["power_dbm"] = parse_power_dbm(params["power_dbm"])
        if params.get("dwell_us") is not None:
            merged["dwell_us"] = int(params["dwell_us"])
        if params.get("excited_ports") is not None:
            merged["excited_ports"] = sorted(set(int(p) for p in params["excited_ports"]))
        for k in ("log_sweep", "suppress_peaks", "fixed_power", "harmonic"):
            if params.get(k) is not None:
                merged[k] = bool(params[k])
        sweeps = int(params.get("sweeps") or params.get("averaging") or 1)
        want_raw = bool(params.get("raw", False))

        sw_cfg = self._current_sweep_settings(merged, standby=True)
        raw = self._measure_averaged_raw(sw_cfg, sweeps)
        processed, raw_dict = self.pipeline.process(
            raw, averaging=1, apply_cal=not want_raw, apply_deembed=not want_raw, use_rolling_avg=False
        )
        return raw_dict if want_raw else processed

    def _cal_measure(self, params: dict) -> dict:
        mtype = params["type"]
        sweeps = int(params.get("sweeps") or 3)
        std_id = int(params.get("standard_id") or 0)
        ts = int(time.time())
        append = bool(params.get("append", False))

        if mtype in ("Open", "Short", "Load", "SlidingLoad", "Reflect"):
            port = int(params.get("port") or 1)
            if port not in (1, 2):
                raise ControlError("invalid_argument", "port must be 1 or 2")
            sw_cfg = self._current_sweep_settings({"excited_ports": [port]}, standby=True)
            raw = self._measure_averaged_raw(sw_cfg, sweeps)
            refl = raw.s11 if port == 1 else raw.s22
            self.pipeline.cal.set_oneport(mtype, port, raw.frequencies_hz, refl,
                                          standard_id=std_id, timestamp=ts, append=append)
        elif mtype in ("Through", "Line"):
            p1 = int(params.get("port1") or 1)
            p2 = int(params.get("port2") or 2)
            if {p1, p2} != {1, 2}:
                raise ControlError("invalid_argument", "Through/Line ports must be (1, 2) or (2, 1)")
            sw_cfg = self._current_sweep_settings({"excited_ports": [1, 2]}, standby=True)
            raw = self._measure_averaged_raw(sw_cfg, sweeps)
            if p1 == 1 and p2 == 2:
                self.pipeline.cal.set_twoport(
                    mtype, 1, 2, raw.frequencies_hz, raw.s11, raw.s21, raw.s12, raw.s22,
                    standard_id=std_id, timestamp=ts,
                    reverse_standard=bool(params.get("reverse_standard", False)), append=append,
                )
            else:
                self.pipeline.cal.set_twoport(
                    mtype, 2, 1, raw.frequencies_hz, raw.s22, raw.s12, raw.s21, raw.s11,
                    standard_id=std_id, timestamp=ts,
                    reverse_standard=bool(params.get("reverse_standard", False)), append=append,
                )
        elif mtype == "Isolation":
            sw_cfg = self._current_sweep_settings({"excited_ports": [1, 2]}, standby=True)
            raw = self._measure_averaged_raw(sw_cfg, sweeps)
            self.pipeline.cal.set_isolation_2port(raw.frequencies_hz, raw.s21, raw.s12, timestamp=ts)
        else:
            raise ControlError("invalid_argument", f"unsupported measurement type: {mtype}")

        self.store.update_calibration(self.pipeline.cal_state())
        return self.store.calibration

    def _load_cal_text(self, json_text: str, source: str, *, adopt: bool) -> dict:
        info = self.pipeline.cal.from_json(json_text)
        self.pipeline.cal_source = source
        self.pipeline.cal_enabled = bool(info.get("active"))
        if adopt and info.get("active") and info.get("start_hz") is not None:
            upd = {
                "start_hz": int(round(info["start_hz"])),
                "stop_hz": int(round(info["stop_hz"])),
                "points": int(info["points"]),
                "log_sweep": bool(info.get("is_log", False)),
                "preset": None,
            }
            if info.get("ports"):
                upd["excited_ports"] = [int(p) for p in info["ports"]]
            if upd["stop_hz"] > self._limits()["max_hz"]:
                upd["harmonic"] = True
            self.store.update_settings(upd)
            self.pipeline.reset_averaging()
        self.store.update_calibration(self.pipeline.cal_state())
        return self.store.calibration
