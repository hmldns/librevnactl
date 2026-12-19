"""Human & agentic CLI entry point, direct/daemon routing, and offline verification tools."""
from __future__ import annotations

import argparse
from concurrent.futures import Future
import getpass
import json
import math
import os
from pathlib import Path
import shlex
import signal
import socket
import sys
import time
import webbrowser

import numpy as np

from . import __version__, mathlib, permissions, skills, touchstone
from .config import AppConfig, load_config
from .control import CAL_MEAS_TYPES, CAL_TYPES, WRITES, Controller, ProcessingPipeline
from .demo import make_demo_pair
from .driver import LibreVNA
from .errors import ControlError, control_error
from .hub import Hub
from .identity import Identity, select_identity
from .ipc import Client, Endpoint, Ownership, Service, ServiceAbsent, known_services
from .librecal import STANDARDS as LIBRECAL_STANDARDS, LibreCAL, list_librecal_devices, probe_librecal_status
from .library import Library
from .protocol import format_frequency, parse_frequency
from .session import SessionStore
from .state import StateStore
from .usb import list_devices
from .web import WebConfig, WebServer, load_token
from .worker import DeviceWorker, log_path

SLOW_TIMEOUT = 300.0


def default_actor() -> str:
    return f"{getpass.getuser()}@{socket.gethostname().split('.')[0]}"[:64]


def positive_float(text: str) -> float:
    val = float(text)
    if not math.isfinite(val) or val <= 0:
        raise argparse.ArgumentTypeError("must be positive and finite")
    return val


def parse_ports_arg(text: str) -> list[int]:
    vals = []
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        p = int(part)
        if p not in (1, 2):
            raise argparse.ArgumentTypeError("ports must be 1, 2 or 1,2")
        if p not in vals:
            vals.append(p)
    if not vals:
        raise argparse.ArgumentTypeError("specify at least one port (1, 2 or 1,2)")
    return vals


def flatten(data, prefix=""):
    for key, value in data.items():
        if isinstance(value, dict):
            yield from flatten(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


def show(data, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(data, indent=2, allow_nan=False))
        return
    if isinstance(data, list):
        for item in data:
            print(item)
        return
    for key, value in flatten(data):
        if key.endswith("_hz") and isinstance(value, (int, float)) and value is not None:
            value = f"{value:.0f} ({format_frequency(value, unit=True)})"
        elif isinstance(value, float):
            value = f"{value:.6g}"
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            value = "; ".join(" ".join(f"{k}={v}" for k, v in item.items()) for item in value)
        print(f"{key:36s} {value}")


def _build_app_config(args) -> AppConfig:
    cfg = load_config(args.config)
    if getattr(args, "cal", None):
        cfg.calibration.file = Path(os.path.expanduser(args.cal))
        cfg.calibration.enabled = True
        cfg.explicit_cal = True
    if getattr(args, "calkit", None):
        cfg.calibration.calkit = Path(os.path.expanduser(args.calkit))
        cfg.explicit_calkit = True
    if getattr(args, "preset", None):
        cfg.display.preset = args.preset
        cfg.explicit_preset = True
    if getattr(args, "adopt_sweep", None):
        cfg.calibration.adopt_sweep = args.adopt_sweep
    if getattr(args, "fresh", False):
        cfg.restore_state = False
    return cfg


def parse_cal_port_arg(text: str):
    low = text.strip().lower()
    if low in ("auto", "unused", "off", "none"):
        return "auto" if low == "auto" else "unused"
    try:
        val = int(low)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port mapping must be 1..4, auto, or unused") from exc
    if not 1 <= val <= 4:
        raise argparse.ArgumentTypeError("LibreCAL port must be 1..4, auto, or unused")
    return val


def _resolve_runtime(args) -> tuple[Identity, object, object, object]:
    if args.demo:
        vna_factory, cal_factory, cal_list_fn, _ = make_demo_pair()
        return Identity(location="demo", serial="DEMO00000001", product="Demo LibreVNA"), vna_factory, cal_factory, cal_list_fn
    known = [Identity(**item["identity"]) for item in known_services() if isinstance(item.get("identity"), dict)]
    ident = select_identity(location=args.device, serial=args.serial, known=known)
    return ident, LibreVNA, LibreCAL, list_librecal_devices


class DirectConnection:
    """Own the LibreVNA directly for one CLI command when no daemon runs."""

    def __init__(
        self,
        identity: Identity,
        *,
        factory=LibreVNA,
        librecal_factory=LibreCAL,
        librecal_list_fn=list_librecal_devices,
        timeout=2.0,
        app_config=None,
        actor="cli",
        session: SessionStore | None = None,
    ):
        self.identity = identity
        self.app_config = app_config
        self.store = StateStore(identity)
        self.library = Library()
        self.pipeline = ProcessingPipeline()
        persist = (factory is LibreVNA) and (app_config.persist_state if app_config is not None else True)
        self.session = session if session is not None else SessionStore(enabled=persist)
        self.ownership = Ownership(Endpoint(identity).lock)
        self.device = factory(location=identity.location, serial=identity.serial, timeout=timeout)
        self.controller = Controller(
            self.device, self.store, self.library, self.pipeline, self.session,
            librecal_factory=librecal_factory,
        )
        self.hub = Hub(
            self.store, self.library, self._execute,
            pipeline=self.pipeline, session=self.session,
            librecal_factory=librecal_factory, librecal_list_fn=librecal_list_fn,
        )
        self.actor = actor

    def _execute(self, operation: str, params: dict, timeout: float) -> Future:
        fut: Future = Future()
        fut.set_running_or_notify_cancel()
        try:
            if operation == "stop":
                raise ControlError("no_service", "no owner is running")
            fut.set_result(self.controller.execute(operation, params))
        except Exception as exc:
            fut.set_exception(control_error(exc))
        return fut

    def __enter__(self) -> "DirectConnection":
        self.ownership.acquire()
        try:
            self.device.open()
            self.store.update_device(self.device.info())
            try:
                self.store.update_hardware_status(self.device.status())
            except Exception:
                pass
            self.controller.apply_startup_config(self.app_config)
            self.store.transition("connected")
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *args) -> None:
        try:
            self.device.close()
        finally:
            self.ownership.close()

    def request(self, operation: str, params: dict | None = None) -> dict:
        return self.hub.request(operation, params or {}, actor=self.actor, timeout=SLOW_TIMEOUT)


class RemoteConnection:
    def __init__(self, client: Client):
        self.client = client

    def request(self, operation: str, params: dict | None = None) -> dict:
        return self.client.request(operation, params or {})


def _connect(args, app_config: AppConfig, *, require_service: bool = False):
    """Context manager yielding either RemoteConnection (to running daemon) or DirectConnection."""
    ident, factory, cal_factory, cal_list_fn = _resolve_runtime(args)
    ep = Endpoint(ident)
    client = Client(ep, timeout=SLOW_TIMEOUT, actor=args.actor, lock=args.lock, writes=WRITES)

    class _Ctx:
        def __init__(self):
            self._direct = None

        def __enter__(self):
            try:
                client.request("describe")
                return RemoteConnection(client)
            except ServiceAbsent:
                if require_service:
                    raise
                self._direct = DirectConnection(
                    ident,
                    factory=factory,
                    librecal_factory=cal_factory,
                    librecal_list_fn=cal_list_fn,
                    timeout=args.timeout,
                    app_config=app_config,
                    actor=args.actor,
                )
                return self._direct.__enter__()

        def __exit__(self, *exc):
            if self._direct is not None:
                return self._direct.__exit__(*exc)
            return False

    return _Ctx()


def _start_owner(ident: Identity, factory, args, app_config: AppConfig, *,
                 librecal_factory=LibreCAL, librecal_list_fn=list_librecal_devices,
                 listen: str | None = None, web_port: int | None = None, enable_web: bool | None = None,
                 require_token: bool | None = None):
    ep = Endpoint(ident)
    worker = DeviceWorker(
        ident, app_config=app_config, timeout=args.timeout,
        factory=factory, librecal_factory=librecal_factory,
    )
    extra: dict = {}
    web_server: WebServer | None = None
    use_web = app_config.web if enable_web is None else enable_web
    hub = Hub(
        worker.store, worker.library, worker.submit,
        pipeline=worker.pipeline, session=worker.session, extra=extra,
        librecal_factory=librecal_factory, librecal_list_fn=librecal_list_fn,
    )
    if use_web:
        explicit_port = (web_port is not None) or app_config.web_port_explicit
        req_tok = app_config.web_require_token if require_token is None else require_token
        wcfg = WebConfig(
            listen=listen or app_config.listen,
            port=app_config.web_port if web_port is None else web_port,
            allow_port_fallback=not explicit_port,
            require_token=req_tok,
        )
        web_server = WebServer(hub, worker.store, wcfg)
        web_server.start()
        extra["web"] = web_server.public()
    service = Service(ep, hub, worker.store, extra=extra)
    try:
        service.start()
    except BaseException:
        if web_server is not None:
            web_server.close()
        raise
    worker.start()
    return ep, worker, service, web_server


def _add_regime_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--start", help="start frequency, e.g. 5.6G")
    p.add_argument("--stop", help="stop frequency, e.g. 6G")
    p.add_argument("--center", help="center frequency, e.g. 5.8G")
    p.add_argument("--span", help="frequency span, e.g. 400M")
    p.add_argument("--points", type=int, help="number of sweep points (2..50000; >4501 auto-segmented)")
    p.add_argument("--ifbw", help="IF bandwidth, e.g. 1k, 500, 10k (6 Hz..50 kHz)")
    p.add_argument("--power", dest="power_dbm", help="excitation power in dBm (-40..0)")
    p.add_argument("--dwell", dest="dwell_us", type=int, help="extra settling dwell time in microseconds (0..10239)")
    p.add_argument("--ports", dest="excited_ports", type=parse_ports_arg, help="excited ports: 1,2 or 1 or 2")
    p.add_argument("--log", dest="log_sweep", action="store_true", default=None, help="logarithmic frequency spacing")
    p.add_argument("--linear", dest="log_sweep", action="store_false", help="linear frequency spacing")
    p.add_argument("--suppress-peaks", dest="suppress_peaks", action="store_true", default=None)
    p.add_argument("--no-suppress-peaks", dest="suppress_peaks", action="store_false")
    p.add_argument("--harmonic", dest="harmonic", action="store_true", default=None, help="allow >6 GHz harmonic mixing (up to 18 GHz)")
    p.add_argument("--no-harmonic", dest="harmonic", action="store_false")
    p.add_argument("--averaging", type=int, help="complex sweep averaging count (1..64)")
    p.add_argument("--ref-in", choices=("internal", "external", "auto"), help="10 MHz reference clock input")
    p.add_argument("--ref-out", help="reference clock output: off, 10M or 100M")
    p.add_argument("--dut", dest="dut_name", help="DUT name used in Touchstone export filenames & headers")


def _extract_regime_params(args) -> dict:
    params: dict = {}
    for k in ("start", "stop", "center", "span", "points", "ifbw", "power_dbm", "dwell_us",
              "excited_ports", "log_sweep", "suppress_peaks", "harmonic", "averaging", "ref_in", "dut_name"):
        v = getattr(args, k, None)
        if v is not None:
            params[k] = v
    if getattr(args, "ref_out", None) is not None:
        ro = str(args.ref_out).strip().lower()
        params["ref_out_hz"] = 0 if ro in ("off", "0") else parse_frequency(ro)
    return params


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="librevnactl",
        description="LibreVNA VNA-mode CLI, terminal UI, collaborative web UI and local device service",
    )
    p.add_argument("--version", action="version", version=f"librevnactl {__version__}")
    p.add_argument("--device", help="physical USB location, e.g. 1-8 (or LIBREVNA_DEVICE)")
    p.add_argument("--serial", help="LibreVNA serial number, e.g. 0123456789AB (or LIBREVNA_SERIAL)")
    p.add_argument("--demo", action="store_true", help="use synthetic 2-port LibreVNA (no hardware needed)")
    p.add_argument("--timeout", type=positive_float, default=2.0, help="USB command Ack timeout, seconds")
    p.add_argument("--config", type=Path, help="TOML configuration file to preload")
    p.add_argument("--cal", help="LibreVNA format-3 .cal file (or library name) to preload")
    p.add_argument("--calkit", help="LibreVNA .calkit file (or library name) to preload")
    p.add_argument("--preset", help="preset name to preload")
    p.add_argument("--fresh", action="store_true", help="ignore saved previous session settings and start from config/defaults")
    p.add_argument("--adopt-sweep", choices=("auto", "always", "never"),
                   help="whether preloading --cal adopts its sweep span & points")
    p.add_argument("--as", dest="actor", default=os.environ.get("LIBREVNA_ACTOR") or default_actor(),
                   help="actor name in shared activity log (or LIBREVNA_ACTOR)")
    p.add_argument("--lock", default=os.environ.get("LIBREVNA_LOCK"), help="control-lock token (or LIBREVNA_LOCK)")
    sub = p.add_subparsers(dest="command", required=True)

    def jf(cmd):
        cmd.add_argument("--json", action="store_true", help="machine-readable JSON output")
        return cmd

    jf(sub.add_parser("devices", aliases=["ports"], help="passively list LibreVNA USB devices"))
    jf(sub.add_parser("info", help="hardware model, firmware, protocol version, serial and limits"))
    jf(sub.add_parser("status", help="fresh hardware status (PLL locks, temps) and owner state"))
    jf(sub.add_parser("describe", help="cached shared state without waiting for a sweep"))

    log_p = jf(sub.add_parser("log", help="owner connection history"))
    log_p.add_argument("--lines", type=int, default=20)

    set_p = jf(sub.add_parser("set", help="change VNA sweep/IFBW/power/ports/clock regime"))
    _add_regime_args(set_p)

    ac_p = jf(sub.add_parser("apply-config", help="atomically apply a TOML config file to the active owner"))
    ac_p.add_argument("path", type=Path)

    sw_p = sub.add_parser("sweep", help="acquire one deterministic sweep (default: current regime)")
    _add_regime_args(sw_p)
    sw_p.add_argument("--raw", action="store_true", help="bypass calibration and de-embedding")
    sw_p.add_argument("--sweeps", type=int, help="average N sweeps")
    sw_p.add_argument("--format", choices=("table", "csv", "json", "s2p", "s1p"), default="table")

    st_p = sub.add_parser("stream", help="stream sweeps as newline-delimited JSON (JSONL)")
    st_p.add_argument("--count", type=int, help="stop after N sweeps")
    st_p.add_argument("--duration", type=positive_float, help="stop after seconds")
    st_p.add_argument("--raw", action="store_true", help="stream raw sweeps instead of calibrated")

    sum_p = jf(sub.add_parser("summary", help="structured 2-port RF metrics (match, bandwidths, insertion loss, markers)"))
    sum_p.add_argument("--threshold", type=float, help="return-loss threshold dB (default -10)")
    sum_p.add_argument("--source", default="live", help="'live' or stored trace name")

    exp_p = jf(sub.add_parser("export", help="export Touchstone .s2p or .s1p from a fresh sweep or stored trace"))
    exp_p.add_argument("output", type=Path, nargs="?", default=Path("."),
                       help="output file (.s2p/.s1p) or directory (auto-named with DUT, datetime, freq & points)")
    exp_p.add_argument("--source", default="live")
    exp_p.add_argument("--ports", type=int, choices=(1, 2), help="1 for .s1p or 2 for .s2p (default: from extension or 2)")
    exp_p.add_argument("--dut", dest="dut_name", help="DUT name override for filename and header comment")
    exp_p.add_argument("--raw", action="store_true")
    exp_p.add_argument("--overwrite", action="store_true")

    tdr_p = sub.add_parser("tdr", help="time-domain reflectometry / transmission impulse via C++17 FFT")
    tdr_p.add_argument("--param", choices=("s11", "s22", "s21", "s12"), default="s11")
    tdr_p.add_argument("--mode", choices=("auto", "lowpass_step", "lowpass_impulse", "bandpass"))
    tdr_p.add_argument("--vf", type=float, help="velocity factor (0.1..1.0, default 0.66)")
    tdr_p.add_argument("--window", choices=("rectangular", "none", "hamming", "hann", "blackman", "gaussian", "kaiser"))
    tdr_p.add_argument("--max", dest="max_distance_m", type=float, help="max distance in meters")
    tdr_p.add_argument("--source", default="live")
    tdr_p.add_argument("--format", choices=("summary", "csv", "json"), default="summary")

    # Calibration subcommands (format-3 compatible)
    cal = sub.add_parser("cal", help="LibreVNA format-3 calibration (manual & LibreCAL auto-cal)")
    cal_sub = cal.add_subparsers(dest="cal_command", required=True)
    jf(cal_sub.add_parser("status", help="active calibration info, setup name, params, and interpolation status"))
    jf(cal_sub.add_parser("list", help="list .cal files in library and ./calibrations"))
    cset_p = jf(cal_sub.add_parser("setup", help="get or rename the active calibration's setup name (updates .cal metadata)"))
    cset_p.add_argument("name", nargs="?", help="setup label saved in active .cal metadata (spaces -> _ in filenames)")
    cset_p.add_argument("--clear", action="store_true", help="clear active calibration setup name")
    cset_p.add_argument("--no-save", action="store_true", help="only update in memory without writing back to .cal file")
    cl_p = jf(cal_sub.add_parser("load", help="load a LibreVNA format-3 .cal file"))
    cl_p.add_argument("target", help="path to .cal file or library name")
    cl_p.add_argument("--adopt-sweep", action="store_true", help="set sweep span/points to match calibration grid")
    cs_p = jf(cal_sub.add_parser("save", help="save current calibration as LibreVNA format-3 .cal"))
    cs_p.add_argument("target", nargs="?", help="name or file path (.cal); auto-generated from setup + grid if omitted")
    cs_p.add_argument("--setup", help="setup name to save inside .cal metadata & filename")
    cs_p.add_argument("--replace", action="store_true")
    cm_p = jf(cal_sub.add_parser("measure", help="measure raw standard averaged over N sweeps"))
    cm_p.add_argument("type", choices=CAL_MEAS_TYPES)
    cm_p.add_argument("--port", type=int, choices=(1, 2), default=1)
    cm_p.add_argument("--port1", type=int, choices=(1, 2), default=1)
    cm_p.add_argument("--port2", type=int, choices=(1, 2), default=2)
    cm_p.add_argument("--sweeps", type=int, default=3)
    cm_p.add_argument("--append", action="store_true", help="append (for SlidingLoad or multi-Line TRL)")
    cm_p.add_argument("--reverse-standard", action="store_true")
    cc_p = jf(cal_sub.add_parser("compute", help="compute error terms from measured standards (SOLT, SOLR unknown through, OSL, TRL)"))
    cc_p.add_argument("type", choices=CAL_TYPES)
    cc_p.add_argument("--ports", type=parse_ports_arg, default=[1, 2])
    cc_p.add_argument("--setup", help="setup name stored with calibration params")
    cc_p.add_argument("--thru-delay", dest="thru_delay", help="optional SOLR approximate through delay hint, e.g. 150ps or 1.4ns (default: auto)")
    cc_p.add_argument("--flip-phase", action="store_true", help="invert SOLR ±180° square-root phase branch if needed")

    def _add_auto_cal_args(ap: argparse.ArgumentParser) -> None:
        ap.add_argument("--setup", help="setup name saved with calibration params & filename (e.g. 'SMA coax 30cm')")
        ap.add_argument("--start", help="calibration start frequency (defaults to current sweep start)")
        ap.add_argument("--stop", help="calibration stop frequency (defaults to current sweep stop)")
        ap.add_argument("--points", type=int, help="calibration sweep points (2..50000; <=4501 hardware single sweep)")
        ap.add_argument("--ifbw", help="calibration IFBW, e.g. 1k, 5k")
        ap.add_argument("--power", dest="power_dbm", help="calibration power in dBm (-40..0)")
        ap.add_argument("--port1", type=parse_cal_port_arg, default=1, help="LibreCAL port on VNA Port 1: 1..4, auto, or unused (default 1)")
        ap.add_argument("--port2", type=parse_cal_port_arg, default=2, help="LibreCAL port on VNA Port 2: 1..4, auto, or unused (default 2)")
        ap.add_argument("--coeff-set", default="FACTORY", help="LibreCAL coefficient set (default FACTORY)")
        ap.add_argument("--sweeps", type=int, default=3, help="sweeps averaged per standard (1..32, default 3)")
        ap.add_argument("--librecal-serial", dest="librecal_serial", help="specific LibreCAL serial number")
        ap.add_argument("--allow-unstable-temp", action="store_true", help="allow calibrating before LibreCAL heater stabilizes")
        ap.add_argument("--isolation", action="store_true", help="also capture 2-port isolation while ports are on LOAD")
        ap.add_argument("--no-save", action="store_true", help="activate calibration without saving a named .cal to library")
        ap.add_argument("--save-name", help="explicit .cal name or path (defaults to setup + type + grid)")
        ap.add_argument("--no-replace", action="store_true", help="fail if target .cal file already exists")

    _add_auto_cal_args(jf(cal_sub.add_parser("auto", aliases=["librecal"], help="run automatic SOLT/OSL calibration using LibreCAL")))
    jf(cal_sub.add_parser("on", help="enable active calibration"))
    jf(cal_sub.add_parser("off", help="bypass active calibration (show raw)"))
    jf(cal_sub.add_parser("clear", help="clear calibration and measured standards"))
    jf(cal_sub.add_parser("delete", help="delete calibration from library")).add_argument("name")
    jf(cal_sub.add_parser("calkit", help="load a .calkit file")).add_argument("target")
    jf(cal_sub.add_parser("error-terms", help="dump computed 12-term error coefficients"))

    # LibreCAL eCal module subcommands
    lc = sub.add_parser("librecal", help="LibreCAL electronic calibration module control & automatic calibration")
    lc_sub = lc.add_subparsers(dest="librecal_command", required=True)
    jf(lc_sub.add_parser("list", help="passively list connected LibreCAL USB devices"))
    lcs_p = jf(lc_sub.add_parser("status", help="query live LibreCAL temperature, stability, firmware & ports"))
    lcs_p.add_argument("--librecal-serial", dest="librecal_serial")
    lcd_p = jf(lc_sub.add_parser("detect", help="auto-detect VNA Port 1/2 to LibreCAL port wiring"))
    lcd_p.add_argument("--librecal-serial", dest="librecal_serial")
    lcp_p = jf(lc_sub.add_parser("port", help="manually switch a LibreCAL port standard (OPEN/SHORT/LOAD/NONE/THROUGH)"))
    lcp_p.add_argument("port", type=int, choices=(1, 2, 3, 4))
    lcp_p.add_argument("standard", choices=tuple(LIBRECAL_STANDARDS) + ("THRU",))
    lcp_p.add_argument("--dest", type=int, choices=(1, 2, 3, 4), help="destination port for THROUGH")
    lcp_p.add_argument("--librecal-serial", dest="librecal_serial")
    lcr_p = jf(lc_sub.add_parser("reset", help="reset all LibreCAL ports to NONE"))
    lcr_p.add_argument("--librecal-serial", dest="librecal_serial")
    _add_auto_cal_args(jf(lc_sub.add_parser("calibrate", help="run automatic SOLT/OSL calibration using LibreCAL")))

    # De-embedding subcommands
    de = sub.add_parser("deembed", help="port extension and impedance renormalization")
    de_sub = de.add_subparsers(dest="deembed_command", required=True)
    jf(de_sub.add_parser("status"))
    ds_p = jf(de_sub.add_parser("set"))
    ds_p.add_argument("--p1-delay", dest="port1_delay", help="port 1 delay e.g. 50ps, 1.2ns")
    ds_p.add_argument("--p1-dc-loss", dest="port1_dc_loss_db", type=float)
    ds_p.add_argument("--p1-loss", dest="port1_loss_db", type=float)
    ds_p.add_argument("--p1-ref-freq", dest="port1_ref_freq")
    ds_p.add_argument("--p2-delay", dest="port2_delay")
    ds_p.add_argument("--p2-dc-loss", dest="port2_dc_loss_db", type=float)
    ds_p.add_argument("--p2-loss", dest="port2_loss_db", type=float)
    ds_p.add_argument("--p2-ref-freq", dest="port2_ref_freq")
    ds_p.add_argument("--z0", dest="z0_ohm", type=float, help="system reference impedance (Ohms, default 50)")
    da_p = jf(de_sub.add_parser("autofit", help="auto-fit port extension from open/short reflection"))
    da_p.add_argument("port", type=int, choices=(1, 2))
    da_p.add_argument("--standard", choices=("open", "short"), default="open")
    da_p.add_argument("--sweeps", type=int, default=3)
    jf(de_sub.add_parser("reset"))

    # Presets
    pr = sub.add_parser("preset", help="sweep + view presets")
    pr_sub = pr.add_subparsers(dest="preset_command", required=True)
    jf(pr_sub.add_parser("list"))
    for name in ("show", "apply", "delete"):
        jf(pr_sub.add_parser(name)).add_argument("name")
    ps_p = jf(pr_sub.add_parser("save"))
    ps_p.add_argument("name")
    ps_p.add_argument("--description")
    ps_p.add_argument("--replace", action="store_true")

    # Stored memories
    mem = sub.add_parser("memory", help="stored traces shared by all viewers")
    mem_sub = mem.add_subparsers(dest="memory_command", required=True)
    jf(mem_sub.add_parser("list"))
    jf(mem_sub.add_parser("store")).add_argument("name")
    jf(mem_sub.add_parser("delete")).add_argument("name")

    # Shared markers
    mk_p = jf(sub.add_parser("markers", help="set or clear shared markers"))
    mk_p.add_argument("entries", nargs="*", help="ID=FREQ[:LABEL] e.g. 1=5.8G:center, or 'none'")

    # Acquisition pause/resume
    acq_p = jf(sub.add_parser("acquire", help="pause or resume owner continuous sweeping"))
    acq_p.add_argument("state", choices=("on", "off"))

    # Control lock
    lk_p = jf(sub.add_parser("lock", help="lock shared control (prints token or shell export)"))
    lk_p.add_argument("purpose")
    jf(sub.add_parser("unlock", help="release control lock"))
    tk_p = jf(sub.add_parser("take", help="take control from another lock holder"))
    tk_p.add_argument("--purpose")

    # Demo fixture selector
    df_p = jf(sub.add_parser("demo-fixture", help="switch synthetic fixture in --demo mode"))
    df_p.add_argument("fixture", choices=("dut", "open", "short", "load", "thru", "isolation"))

    # Offline verification commands for LibreVNA-GUI parity checks
    ac2_p = jf(sub.add_parser("apply-cal", help="offline: apply a .cal file to a raw .s2p/.s1p Touchstone file"))
    ac2_p.add_argument("input", type=Path, help="raw Touchstone file (.s2p or .s1p)")
    ac2_p.add_argument("--cal-file", required=True, type=Path, help="LibreVNA format-3 .cal file")
    ac2_p.add_argument("-o", "--output", required=True, type=Path, help="output calibrated Touchstone file")
    ac2_p.add_argument("--overwrite", action="store_true")

    cmp_p = jf(sub.add_parser("compare", help="offline: compare two Touchstone files point-by-point (GUI parity check)"))
    cmp_p.add_argument("reference", type=Path)
    cmp_p.add_argument("candidate", type=Path)

    # Daemon, TUI, Web, Permissions
    web_p = sub.add_parser("web", help="print web UI link with access token")
    web_p.add_argument("--open", action="store_true")

    tui_p = sub.add_parser("tui", help="interactive terminal UI (attaches to owner or becomes owner)")
    tui_p.add_argument("--no-web", action="store_true")
    tui_p.add_argument("--web-token", action="store_true", help="require access token for the Web UI")
    tui_p.add_argument("--listen")
    tui_p.add_argument("--web-port", type=int)
    tui_p.add_argument("--fresh", action="store_true", default=argparse.SUPPRESS,
                       help="ignore saved previous session settings and start from config/defaults")

    dm = sub.add_parser("daemon", help="foreground owner service with Unix RPC and web UI")
    dm_sub = dm.add_subparsers(dest="daemon_command", required=True)
    dm_run = dm_sub.add_parser("run")
    dm_run.add_argument("--listen", help="web bind address (0.0.0.0 shares on LAN)")
    dm_run.add_argument("--web-port", type=int)
    dm_run.add_argument("--no-web", action="store_true")
    dm_run.add_argument("--web-token", action="store_true", help="require access token for the Web UI")
    dm_run.add_argument("--fresh", action="store_true", default=argparse.SUPPRESS,
                        help="ignore saved previous session settings and start from config/defaults")
    for name in ("status", "stop"):
        jf(dm_sub.add_parser(name))

    sess = sub.add_parser("session", help="inspect or clear preserved last-used session settings")
    sess_sub = sess.add_subparsers(dest="session_command", required=True)
    jf(sess_sub.add_parser("show", help="show preserved session settings"))
    jf(sess_sub.add_parser("clear", help="clear preserved session settings (next start uses config/defaults)"))

    perm = sub.add_parser("permissions", help="preview or install Linux udev USB access rules")
    perm_sub = perm.add_subparsers(dest="permissions_command", required=True)
    for name in ("show", "install"):
        pp = jf(perm_sub.add_parser(name))
        pp.add_argument("--user")

    sk = sub.add_parser("skill", help="install or inspect the librevnactl Agent Skill (Codex, Claude, Gemini, Pi, Hermes)")
    sk_sub = sk.add_subparsers(dest="skill_command", required=True)
    jf(sk_sub.add_parser("show", help="print packaged SKILL.md"))
    jf(sk_sub.add_parser("status", help="show installation status across agent harnesses"))
    sk_inst = jf(sk_sub.add_parser("install", help="install ~/.agents/skills/librevnactl and link agent harnesses"))
    sk_inst.add_argument(
        "--targets",
        help=f"comma-separated agent targets to link ({', '.join(skills.TARGET_NAMES)}); default: auto-detect installed agents",
    )
    sk_inst.add_argument("--all", dest="all_targets", action="store_true", help="link all supported agent skill directories")
    sk_inst.add_argument("--force", action="store_true", help="replace conflicting existing files or symlinks")
    jf(sk_sub.add_parser("uninstall", help="remove installed librevnactl skill and symlinks"))

    return p


def _format_sweep_output(sweep: dict, fmt: str) -> None:
    f = np.asarray(sweep["frequencies_hz"], dtype=float)
    s11 = mathlib.as_complex(sweep["s11"])
    s21 = mathlib.as_complex(sweep["s21"])
    s12 = mathlib.as_complex(sweep["s12"])
    s22 = mathlib.as_complex(sweep["s22"])
    if fmt == "json":
        print(json.dumps(sweep, indent=2, allow_nan=False))
        return
    if fmt in ("s1p", "s2p"):
        ports = 1 if fmt == "s1p" else 2
        print(touchstone.render(f, s11, s21, s12, s22, ports=ports, z0=float(sweep.get("z0_ohm", 50.0))), end="")
        return
    s11_db, s21_db, s12_db, s22_db = mathlib.db(s11), mathlib.db(s21), mathlib.db(s12), mathlib.db(s22)
    vswr = mathlib.swr(s11)
    z1 = mathlib.impedance(s11, float(sweep.get("z0_ohm", 50.0)))
    if fmt == "csv":
        print("frequency_hz,s11_re,s11_im,s21_re,s21_im,s12_re,s12_im,s22_re,s22_im,s11_db,s21_db,s12_db,s22_db,swr,r_ohm,x_ohm")
        for i in range(len(f)):
            print(
                f"{f[i]:.3f},{s11[i].real:.8g},{s11[i].imag:.8g},{s21[i].real:.8g},{s21[i].imag:.8g},"
                f"{s12[i].real:.8g},{s12[i].imag:.8g},{s22[i].real:.8g},{s22[i].imag:.8g},"
                f"{s11_db[i]:.3f},{s21_db[i]:.3f},{s12_db[i]:.3f},{s22_db[i]:.3f},{vswr[i]:.3f},{z1[i].real:.3f},{z1[i].imag:.3f}"
            )
        return
    print(f"{'FREQ':>12s}  {'S11 dB':>8s}  {'SWR':>6s}  {'S21 dB':>8s}  {'S12 dB':>8s}  {'S22 dB':>8s}  {'R Ω':>8s}  {'X Ω':>8s}")
    for i in range(len(f)):
        print(
            f"{format_frequency(f[i], 3, unit=True):>12s}  {s11_db[i]:8.2f}  {vswr[i]:6.2f}  "
            f"{s21_db[i]:8.2f}  {s12_db[i]:8.2f}  {s22_db[i]:8.2f}  {z1[i].real:8.2f}  {z1[i].imag:8.2f}"
        )


def _cmd_daemon(args, app_config: AppConfig) -> int:
    if args.daemon_command == "status":
        ident, _, _, _ = _resolve_runtime(args)
        client = Client(Endpoint(ident), timeout=args.timeout, actor=args.actor)
        show(client.request("describe"), args.json)
        return 0
    if args.daemon_command == "stop":
        ident, _, _, _ = _resolve_runtime(args)
        client = Client(Endpoint(ident), timeout=args.timeout, actor=args.actor, lock=args.lock)
        show(client.request("stop"), args.json)
        return 0

    # daemon run
    ident, factory, cal_factory, cal_list_fn = _resolve_runtime(args)
    enable_web = False if args.no_web else app_config.web
    req_tok = True if args.web_token else app_config.web_require_token
    ep, worker, service, web_server = _start_owner(
        ident, factory, args, app_config,
        librecal_factory=cal_factory, librecal_list_fn=cal_list_fn,
        listen=args.listen, web_port=args.web_port, enable_web=enable_web, require_token=req_tok,
    )
    stop_event = signal.SIGTERM

    def _handle_sig(_sig, _frame):
        worker.stop()

    old_int = signal.signal(signal.SIGINT, _handle_sig)
    old_term = signal.signal(stop_event, _handle_sig)
    print(f"librevnactl owner started (USB {ident.location or 'auto'}, SN {ident.serial or 'auto'})", flush=True)
    print(f"Unix socket: {ep.socket}", flush=True)
    if web_server is not None:
        print(f"Web UI: {web_server.link()}", flush=True)
    try:
        while not worker.finished.wait(0.25):
            pass
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(stop_event, old_term)
        worker.stop()
        worker.join()
        service.close()
        if web_server is not None:
            web_server.close()
    return 0


def _cmd_tui(args, app_config: AppConfig) -> int:
    from .tui import LibreVNAApp

    ident, factory, cal_factory, cal_list_fn = _resolve_runtime(args)
    ep = Endpoint(ident)
    client = Client(ep, timeout=SLOW_TIMEOUT, actor=args.actor, lock=args.lock, writes=WRITES)

    owns = False
    worker = service = web_server = None
    web_link = None
    try:
        desc = client.request("describe")
        web_pub = (desc.get("service") or {}).get("web")
        if web_pub:
            web_link = f"{web_pub['url']}?token={load_token()}" if web_pub.get("require_token") else web_pub["url"]
    except ServiceAbsent:
        enable_web = False if args.no_web else app_config.web
        req_tok = True if args.web_token else app_config.web_require_token
        ep, worker, service, web_server = _start_owner(
            ident, factory, args, app_config,
            librecal_factory=cal_factory, librecal_list_fn=cal_list_fn,
            listen=args.listen, web_port=args.web_port, enable_web=enable_web, require_token=req_tok,
        )
        owns = True
        if web_server is not None:
            web_link = web_server.link()

    try:
        tui_session = worker.session if (owns and worker is not None) else SessionStore(
            enabled=(not args.demo) and app_config.persist_state
        )
        app = LibreVNAApp(
            client,
            app_config=app_config,
            session=tui_session,
            demo=bool(args.demo),
            owns_service=owns,
            web_link=web_link,
        )
        app.run()
    finally:
        if owns and worker is not None:
            worker.stop()
            worker.join()
        if service is not None:
            service.close()
        if web_server is not None:
            web_server.close()
    return 0


def _dispatch(args) -> int:
    cmd = args.command

    if cmd in ("devices", "ports"):
        devs = list_devices()
        cals = list_librecal_devices()
        if args.json:
            combined = [{**d, "role": "vna"} for d in devs] + [{**c, "role": "librecal"} for c in cals]
            print(json.dumps(combined, indent=2))
        elif not devs and not cals:
            print("No LibreVNA or LibreCAL devices found on USB.")
        else:
            for d in devs:
                flags = []
                if d["candidate"]:
                    flags.append("LibreVNA")
                if not d["accessible"]:
                    flags.append("NO-ACCESS")
                if d.get("claimed_driver") == "usbfs":
                    flags.append("BUSY(usbfs)")
                print(
                    f"USB {d['location']:10s} {d['vid_pid']}  SN={d['serial'] or '-':14s}  "
                    f"product={d['product'] or '-':8s}  {' '.join(flags)}"
                )
            for c in cals:
                flags = ["LibreCAL"]
                if c.get("tty"):
                    flags.append(c["tty"])
                if not c["accessible"]:
                    flags.append("NO-ACCESS")
                if c.get("vendor_driver") == "usbfs":
                    flags.append("BUSY(usbfs)")
                print(
                    f"USB {c['location']:10s} {c['vid_pid']}  SN={c['serial'] or '-':14s}  "
                    f"product={c['product'] or '-':8s}  {' '.join(flags)}"
                )
        return 0

    if cmd == "librecal" and args.librecal_command == "list" and not args.demo:
        show({"devices": list_librecal_devices()}, args.json)
        return 0

    if cmd == "librecal" and args.librecal_command == "status" and not args.demo:
        show(probe_librecal_status(serial=args.librecal_serial), args.json)
        return 0

    if cmd == "permissions":
        rule = permissions.prepare_rule(username=args.user)
        if args.permissions_command == "show":
            if args.json:
                print(json.dumps({"filename": rule.filename, "user": rule.username, "uid": rule.uid, "rule": rule.text}, indent=2))
            else:
                print(f"# /etc/udev/rules.d/{rule.filename}\n{rule.text}", end="")
        else:
            show(permissions.install_rule(rule), args.json)
        return 0

    if cmd == "skill":
        sc = args.skill_command
        if sc == "show":
            text = skills.packaged_skill_text()
            if args.json:
                show({"skill": skills.SKILL_NAME, "content": text}, True)
            else:
                print(text, end="")
        elif sc == "status":
            res = skills.skill_status()
            if args.json:
                show(res, True)
            else:
                state = "installed (up to date)" if res["up_to_date"] else ("installed (outdated)" if res["installed"] else "not installed")
                print(f"Skill:     {res['skill']} ({state})")
                print(f"Canonical: {res['canonical']}")
                for t in res["targets"]:
                    mark = "linked" if t["linked"] else ("not linked" if t["detected"] else "agent not detected")
                    print(f"  {t['agent']:12s} {mark:20s} {t['path']}")
        elif sc == "install":
            targets = [t.strip().lower() for t in args.targets.split(",") if t.strip()] if args.targets else None
            res = skills.install_skill(targets=targets, all_targets=bool(args.all_targets), force=bool(args.force))
            if args.json:
                show(res, True)
            else:
                print(f"Canonical ({res['canonical_status']}): {res['skill_md']}")
                for t in res["targets"]:
                    if t["status"] != "skipped":
                        print(f"  {t['agent']:12s} {t['status']:10s} {t['path']} -> {t['target']}")
        else:
            res = skills.uninstall_skill()
            if args.json:
                show(res, True)
            else:
                print(f"Removed canonical: {res['removed_canonical']} ({res['canonical']})")
                for p in res["removed_links"]:
                    print(f"  removed link: {p}")
        return 0

    if cmd == "session":
        store = SessionStore(enabled=True)
        if args.session_command == "clear":
            store.clear()
            show({"cleared": str(store.path)}, args.json)
        else:
            data = store.load()
            show({"path": str(store.path), "exists": store.path.is_file(), "session": data}, args.json)
        return 0

    if cmd == "log":
        path = log_path()
        entries = []
        if path.is_file():
            lines = path.read_text(encoding="utf-8").splitlines()[-args.lines :]
            for line in lines:
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    entries.append({"raw": line})
        if args.json:
            print(json.dumps(entries, indent=2))
        else:
            for e in entries:
                print(f"{e.get('timestamp_utc', ''):20s} {e.get('event', ''):10s} {e.get('message', '') or e.get('firmware', '')}")
        return 0

    if cmd == "apply-cal":
        ts = touchstone.read(args.input)
        cal = mathlib.NativeCalibration()
        info = cal.load_file(args.cal_file)
        f = ts["frequencies_hz"]
        s11 = ts["s11"]
        n = len(f)
        s21 = ts["s21"] if ts["s21"] is not None else np.zeros(n, dtype=np.complex128)
        s12 = ts["s12"] if ts["s12"] is not None else np.zeros(n, dtype=np.complex128)
        s22 = ts["s22"] if ts["s22"] is not None else np.zeros(n, dtype=np.complex128)
        c11, c21, c12, c22, interp = cal.correct_2port(f, s11, s21, s12, s22)
        out_ports = 1 if args.output.suffix.lower() == ".s1p" else 2
        dest = touchstone.write(
            args.output, f, c11, c21, c12, c22,
            ports=out_ports, overwrite=args.overwrite,
            comments=[f"Calibrated by librevnactl {__version__} using {args.cal_file.name} ({info['type']}, {interp})"],
            z0=ts["z0"],
        )
        show({"output": str(dest), "cal_type": info["type"], "interpolation": interp, "points": n}, args.json)
        return 0

    if cmd == "compare":
        ref = touchstone.read(args.reference)
        cand = touchstone.read(args.candidate)
        show(mathlib.compare_sweeps(ref, cand), args.json)
        return 0

    app_config = _build_app_config(args)

    if cmd == "daemon":
        return _cmd_daemon(args, app_config)

    if cmd == "tui":
        return _cmd_tui(args, app_config)

    if cmd == "web":
        ident, _, _, _ = _resolve_runtime(args)
        client = Client(Endpoint(ident), timeout=args.timeout, actor=args.actor)
        desc = client.request("describe")
        web_pub = (desc.get("service") or {}).get("web")
        if not web_pub:
            raise ControlError("not_found", "running owner has web UI disabled")
        link = f"{web_pub['url']}?token={load_token()}" if web_pub.get("require_token") else web_pub["url"]
        print(link)
        if args.open:
            webbrowser.open(link)
        return 0

    if cmd == "stream":
        ident, _, _, _ = _resolve_runtime(args)
        client = Client(Endpoint(ident), timeout=SLOW_TIMEOUT, actor=args.actor)
        count = 0
        t0 = time.monotonic()
        for ev in client.events(("sweep",), client="stream"):
            if ev.get("event") != "sweep":
                continue
            print(json.dumps(ev["data"], allow_nan=False), flush=True)
            count += 1
            if args.count and count >= args.count:
                break
            if args.duration and (time.monotonic() - t0) >= args.duration:
                break
        return 0

    # Everything else uses running daemon if available, or opens direct connection under flock
    with _connect(args, app_config) as conn:
        if cmd == "info":
            show(conn.request("info"), args.json)
        elif cmd == "status":
            show(conn.request("status"), args.json)
        elif cmd == "describe":
            show(conn.request("describe"), args.json)
        elif cmd == "set":
            params = _extract_regime_params(args)
            show(conn.request("configure", params), args.json)
        elif cmd == "apply-config":
            show(conn.request("apply_config", {"path": str(args.path.resolve())}), args.json)
        elif cmd == "sweep":
            params = _extract_regime_params(args)
            if args.raw:
                params["raw"] = True
            if args.sweeps:
                params["sweeps"] = args.sweeps
            _format_sweep_output(conn.request("sweep", params), args.format)
        elif cmd == "summary":
            if args.source == "live":
                # Ensure at least one sweep exists if direct/idle
                try:
                    conn.request("latest")
                except ControlError as exc:
                    if exc.code == "no_data":
                        data = conn.request("sweep", {})
                        f = np.asarray(data["frequencies_hz"], dtype=float)
                        res = mathlib.summary(
                            f, mathlib.as_complex(data["s11"]), mathlib.as_complex(data["s21"]),
                            mathlib.as_complex(data["s12"]), mathlib.as_complex(data["s22"]),
                            threshold_db=-10.0 if args.threshold is None else args.threshold,
                            z0=float(data.get("z0_ohm", 50.0)),
                        )
                        res["source"] = "live"
                        res["cal_interpolation"] = data.get("cal_interpolation")
                        show(res, args.json)
                        return 0
                    raise
            params = {"source": args.source}
            if args.threshold is not None:
                params["threshold_db"] = args.threshold
            show(conn.request("summary", params), args.json)
        elif cmd == "export":
            if args.source == "live":
                data = conn.request("sweep", {"raw": True} if args.raw else {})
            else:
                data = conn.request("memory_get", {"name": args.source})
            dut = args.dut_name
            if dut is None:
                desc = conn.request("describe")
                dut = str((desc.get("settings") or {}).get("dut_name") or "").strip()
            else:
                dut = dut.strip()
            out_arg = args.output
            is_dir_target = out_arg.is_dir() or out_arg.suffix == ""
            if args.ports is not None:
                ports = args.ports
            elif not is_dir_target and out_arg.suffix.lower() == ".s1p":
                ports = 1
            else:
                ports = 2
            dest_path = (
                out_arg / touchstone.default_filename(data, ports=ports, dut_name=dut, source=args.source)
                if is_dir_target
                else out_arg
            )
            comments = [f"Exported by librevnactl {__version__} (cal={data.get('cal_interpolation', 'none')})"]
            if dut:
                comments.insert(0, f"DUT: {dut}")
            dest = touchstone.write(
                dest_path,
                data["frequencies_hz"],
                mathlib.as_complex(data["s11"]),
                mathlib.as_complex(data["s21"]),
                mathlib.as_complex(data["s12"]),
                mathlib.as_complex(data["s22"]),
                ports=ports,
                overwrite=args.overwrite,
                comments=comments,
                z0=float(data.get("z0_ohm", 50.0)),
            )
            show({"exported": str(dest), "points": data["points"], "ports": ports, "dut_name": dut}, args.json)
        elif cmd == "tdr":
            if args.source == "live":
                try:
                    conn.request("latest")
                except ControlError as exc:
                    if exc.code == "no_data":
                        data = conn.request("sweep", {})
                        res = mathlib.tdr(
                            np.asarray(data["frequencies_hz"], dtype=float),
                            mathlib.as_complex(data[args.param]),
                            mode=args.mode or "auto",
                            window=args.window or "hann",
                            velocity_factor=args.vf or 0.66,
                            max_distance_m=args.max_distance_m,
                            z0=float(data.get("z0_ohm", 50.0)),
                        )
                        _show_tdr(res, args.format)
                        return 0
                    raise
            params = {"source": args.source, "param": args.param}
            if args.mode:
                params["mode"] = args.mode
            if args.window:
                params["window"] = args.window
            if args.vf is not None:
                params["velocity_factor"] = args.vf
            if args.max_distance_m is not None:
                params["max_distance_m"] = args.max_distance_m
            _show_tdr(conn.request("tdr", params), args.format)
        elif cmd == "cal":
            cc = args.cal_command
            if cc == "status":
                show(conn.request("cal_info"), args.json)
            elif cc == "list":
                show(conn.request("cal_list"), args.json)
            elif cc == "setup":
                if args.clear:
                    show(conn.request("cal_setup", {"setup": "", "save_file": not bool(args.no_save)}), args.json)
                elif args.name is not None:
                    show(conn.request("cal_setup", {"setup": args.name, "save_file": not bool(args.no_save)}), args.json)
                else:
                    info = conn.request("cal_info")
                    show({"setup": info.get("setup", ""), "params": info.get("params")}, args.json)
            elif cc == "load":
                show(conn.request("cal_load", {"path": args.target, "adopt_sweep": bool(args.adopt_sweep)}), args.json)
            elif cc == "save":
                params = {"replace": bool(args.replace)}
                if args.target:
                    params["path"] = args.target
                if args.setup is not None:
                    params["setup"] = args.setup
                show(conn.request("cal_save", params), args.json)
            elif cc == "measure":
                params = {"type": args.type, "sweeps": args.sweeps, "append": bool(args.append)}
                if args.type in ("Open", "Short", "Load", "SlidingLoad", "Reflect"):
                    params["port"] = args.port
                elif args.type in ("Through", "Line"):
                    params["port1"] = args.port1
                    params["port2"] = args.port2
                    params["reverse_standard"] = bool(args.reverse_standard)
                show(conn.request("cal_measure", params), args.json)
            elif cc == "compute":
                params = {"type": args.type, "ports": args.ports}
                if args.setup is not None:
                    params["setup"] = args.setup
                if args.thru_delay is not None:
                    params["thru_delay"] = args.thru_delay
                if args.flip_phase:
                    params["flip_phase"] = True
                show(conn.request("cal_compute", params), args.json)
            elif cc in ("auto", "librecal"):
                params = {
                    "port1": args.port1,
                    "port2": args.port2,
                    "coeff_set": args.coeff_set,
                    "sweeps": args.sweeps,
                    "allow_unstable_temp": bool(args.allow_unstable_temp),
                    "include_isolation": bool(args.isolation),
                    "save": not bool(args.no_save),
                    "replace": not bool(args.no_replace),
                }
                for opt_k in ("start", "stop", "points", "ifbw", "power_dbm"):
                    val = getattr(args, opt_k, None)
                    if val is not None:
                        params[opt_k] = val
                if args.setup is not None:
                    params["setup"] = args.setup
                if args.librecal_serial:
                    params["serial"] = args.librecal_serial
                if args.save_name:
                    params["save_name"] = args.save_name
                show(conn.request("cal_librecal", params), args.json)
            elif cc == "on":
                show(conn.request("cal_enable", {"enabled": True}), args.json)
            elif cc == "off":
                show(conn.request("cal_enable", {"enabled": False}), args.json)
            elif cc == "clear":
                show(conn.request("cal_clear"), args.json)
            elif cc == "delete":
                show(conn.request("cal_delete", {"name": args.name}), args.json)
            elif cc == "calkit":
                show(conn.request("cal_calkit_load", {"path": args.target}), args.json)
            elif cc == "error-terms":
                show(conn.request("cal_error_terms"), args.json)
        elif cmd == "librecal":
            lc = args.librecal_command
            if lc == "list":
                show(conn.request("librecal_list"), args.json)
            elif lc == "status":
                params = {"serial": args.librecal_serial} if args.librecal_serial else {}
                show(conn.request("librecal_status", params), args.json)
            elif lc == "detect":
                params = {"serial": args.librecal_serial} if args.librecal_serial else {}
                show(conn.request("librecal_detect_ports", params), args.json)
            elif lc == "port":
                params = {"port": args.port, "standard": args.standard}
                if args.dest is not None:
                    params["dest"] = args.dest
                if args.librecal_serial:
                    params["serial"] = args.librecal_serial
                show(conn.request("librecal_port", params), args.json)
            elif lc == "reset":
                params = {"reset": True}
                if args.librecal_serial:
                    params["serial"] = args.librecal_serial
                show(conn.request("librecal_port", params), args.json)
            elif lc == "calibrate":
                params = {
                    "port1": args.port1,
                    "port2": args.port2,
                    "coeff_set": args.coeff_set,
                    "sweeps": args.sweeps,
                    "allow_unstable_temp": bool(args.allow_unstable_temp),
                    "include_isolation": bool(args.isolation),
                    "save": not bool(args.no_save),
                    "replace": not bool(args.no_replace),
                }
                for opt_k in ("start", "stop", "points", "ifbw", "power_dbm"):
                    val = getattr(args, opt_k, None)
                    if val is not None:
                        params[opt_k] = val
                if args.setup is not None:
                    params["setup"] = args.setup
                if args.librecal_serial:
                    params["serial"] = args.librecal_serial
                if args.save_name:
                    params["save_name"] = args.save_name
                show(conn.request("cal_librecal", params), args.json)
        elif cmd == "deembed":
            dc = args.deembed_command
            if dc == "status":
                show(conn.request("describe")["deembedding"], args.json)
            elif dc == "reset":
                show(conn.request("deembed_set", {"reset": True}), args.json)
            elif dc == "set":
                params = {
                    k: getattr(args, k)
                    for k in ("port1_delay", "port1_dc_loss_db", "port1_loss_db", "port1_ref_freq",
                              "port2_delay", "port2_dc_loss_db", "port2_loss_db", "port2_ref_freq", "z0_ohm")
                    if getattr(args, k) is not None
                }
                show(conn.request("deembed_set", params), args.json)
            elif dc == "autofit":
                show(conn.request("deembed_autofit", {"port": args.port, "standard": args.standard, "sweeps": args.sweeps}), args.json)
        elif cmd == "preset":
            pc = args.preset_command
            if pc == "list":
                show(conn.request("presets"), args.json)
            elif pc == "show":
                show(Library().preset(args.name), args.json)
            elif pc == "apply":
                show(conn.request("preset_apply", {"name": args.name}), args.json)
            elif pc == "save":
                params = {"name": args.name, "replace": bool(args.replace)}
                if args.description:
                    params["description"] = args.description
                show(conn.request("preset_save", params), args.json)
            elif pc == "delete":
                show(conn.request("preset_delete", {"name": args.name}), args.json)
        elif cmd == "memory":
            mc = args.memory_command
            if mc == "list":
                show(conn.request("memories"), args.json)
            elif mc == "store":
                show(conn.request("memory_store", {"name": args.name}), args.json)
            elif mc == "delete":
                show(conn.request("memory_delete", {"name": args.name}), args.json)
        elif cmd == "markers":
            if not args.entries:
                show({"markers": conn.request("describe")["markers"]}, args.json)
            elif len(args.entries) == 1 and args.entries[0].lower() == "none":
                show(conn.request("markers", {"markers": []}), args.json)
            else:
                parsed = []
                for entry in args.entries:
                    id_s, _, rest = entry.partition("=")
                    if not rest:
                        raise ControlError("invalid_argument", f"marker must be ID=FREQ[:LABEL], got {entry!r}")
                    freq_s, _, label = rest.partition(":")
                    item = {"id": int(id_s), "frequency_hz": float(parse_frequency(freq_s))}
                    if label:
                        item["label"] = label
                    parsed.append(item)
                show(conn.request("markers", {"markers": parsed}), args.json)
        elif cmd == "acquire":
            show(conn.request("acquire", {"running": args.state == "on"}), args.json)
        elif cmd == "lock":
            res = conn.request("lock", {"purpose": args.purpose})
            if args.json:
                show(res, True)
            else:
                print(f"export LIBREVNA_LOCK={shlex.quote(res['token'])}")
        elif cmd == "unlock":
            show(conn.request("unlock"), args.json)
        elif cmd == "take":
            params = {"purpose": args.purpose} if args.purpose else {}
            show(conn.request("take", params), args.json)
        elif cmd == "demo-fixture":
            show(conn.request("demo_fixture", {"fixture": args.fixture}), args.json)
    return 0


def _show_tdr(res: dict, fmt: str) -> None:
    if fmt == "json":
        print(json.dumps(res, indent=2, allow_nan=False))
    elif fmt == "csv":
        print(f"distance_m,{res['quantity']}_{res['unit']}")
        for d, v in zip(res["distance_m"], res["values"]):
            print(f"{d},{v}")
    else:
        summary_view = {k: v for k, v in res.items() if k not in ("distance_m", "values")}
        show(summary_view, False)


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    want_json = bool(getattr(args, "json", False) or getattr(args, "format", None) == "json")
    try:
        return _dispatch(args)
    except ControlError as exc:
        if want_json:
            print(json.dumps({"error": exc.as_dict()}, indent=2), file=sys.stderr)
        else:
            print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return 2 if exc.code == "invalid_argument" else 1
    except KeyboardInterrupt:
        return 130
