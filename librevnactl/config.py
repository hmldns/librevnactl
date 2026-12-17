"""TOML configuration loading & preloading rules for librevnactl."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import tomllib

from .errors import ControlError
from .protocol import parse_frequency, parse_ifbw, parse_power_dbm, parse_time_s


def default_config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "librevnactl" / "config.toml"


@dataclass
class SweepConfig:
    start_hz: int | None = None
    stop_hz: int | None = None
    center_hz: int | None = None
    span_hz: int | None = None
    points: int | None = None
    ifbw_hz: int | None = None
    power_dbm: float | None = None
    dwell_us: int | None = None
    excited_ports: tuple[int, ...] | None = None
    log_sweep: bool | None = None
    suppress_peaks: bool | None = None
    fixed_power: bool | None = None
    harmonic: bool | None = None
    averaging: int | None = None
    ref_in: str | None = None
    ref_out_hz: int | None = None

    @property
    def has_range(self) -> bool:
        return any(v is not None for v in (self.start_hz, self.stop_hz, self.center_hz, self.span_hz))


@dataclass
class CalibrationConfig:
    file: Path | None = None
    calkit: Path | None = None
    enabled: bool = True
    adopt_sweep: str = "auto"  # "auto" | "always" | "never"


@dataclass
class DeembeddingConfig:
    port1_delay_s: float = 0.0
    port1_dc_loss_db: float = 0.0
    port1_loss_db: float = 0.0
    port1_ref_freq_hz: float = 0.0
    port2_delay_s: float = 0.0
    port2_dc_loss_db: float = 0.0
    port2_loss_db: float = 0.0
    port2_ref_freq_hz: float = 0.0
    z0_ohm: float = 50.0


@dataclass
class DisplayConfig:
    charts: list[str] = field(default_factory=lambda: ["s11_db", "s21_db"])
    charts_explicit: bool = False
    ref_db: float = 10.0
    range_db: float = 80.0
    threshold_db: float = -10.0
    threshold_explicit: bool = False
    peak_hold: bool = False
    auto_fit: bool = True
    preset: str | None = None


@dataclass
class AppConfig:
    listen: str = "127.0.0.1"
    web_port: int = 8794
    web_port_explicit: bool = False
    web: bool = True
    web_require_token: bool = False
    persist_state: bool = True
    restore_state: bool = True
    explicit_config: bool = False
    explicit_cal: bool = False
    explicit_calkit: bool = False
    explicit_preset: bool = False
    sweep: SweepConfig = field(default_factory=SweepConfig)
    calibration: CalibrationConfig = field(default_factory=CalibrationConfig)
    deembedding: DeembeddingConfig = field(default_factory=DeembeddingConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    source_path: Path | None = None


def _resolve_path(raw: str | Path | None, base_dir: Path | None) -> Path | None:
    if raw is None or raw == "":
        return None
    p = Path(os.path.expanduser(str(raw)))
    if not p.is_absolute() and base_dir is not None:
        candidate = (base_dir / p).resolve()
        if candidate.exists():
            return candidate
    return p.resolve()


def load_config(path: Path | str | None = None) -> AppConfig:
    explicit = path is not None
    cfg_path = Path(path).expanduser() if path is not None else default_config_path()
    raw: dict = {}
    base_dir = cfg_path.parent if cfg_path else None
    if explicit:
        if not cfg_path.is_file():
            raise ControlError("not_found", f"config file not found: {cfg_path}")
        with cfg_path.open("rb") as f:
            raw = tomllib.load(f)
    elif cfg_path.is_file():
        with cfg_path.open("rb") as f:
            raw = tomllib.load(f)

    allowed_top = {
        "listen", "web_port", "web", "sweep", "calibration", "deembedding",
        "display", "preset", "cal", "calkit", "persist_state", "presets",
    }
    unknown = raw.keys() - allowed_top
    if unknown:
        raise ControlError("invalid_argument", f"unknown config keys: {', '.join(sorted(unknown))}")

    cfg = AppConfig(source_path=cfg_path if cfg_path.is_file() else None, explicit_config=explicit)
    if "persist_state" in raw:
        if type(raw["persist_state"]) is not bool:
            raise ControlError("invalid_argument", "persist_state must be true or false")
        cfg.persist_state = raw["persist_state"]

    # Web section or top-level keys (matching nanovnactl)
    web_sec = raw.get("web") if isinstance(raw.get("web"), dict) else {}
    if isinstance(raw.get("web"), bool):
        cfg.web = raw["web"]
    elif "enabled" in web_sec:
        if type(web_sec["enabled"]) is not bool:
            raise ControlError("invalid_argument", "web.enabled must be true or false")
        cfg.web = web_sec["enabled"]
    listen = web_sec.get("listen", raw.get("listen", cfg.listen))
    if not isinstance(listen, str):
        raise ControlError("invalid_argument", "listen must be a string address")
    cfg.listen = listen
    web_port = web_sec.get("port", raw.get("web_port", cfg.web_port))
    if type(web_port) is not int or not 0 <= web_port <= 65535:
        raise ControlError("invalid_argument", "web_port must be 0..65535")
    cfg.web_port = web_port
    cfg.web_port_explicit = ("port" in web_sec) or ("web_port" in raw)
    if "require_token" in web_sec:
        if type(web_sec["require_token"]) is not bool:
            raise ControlError("invalid_argument", "web.require_token must be true or false")
        cfg.web_require_token = web_sec["require_token"]

    # Shorthand top-level preset / cal / calkit
    if "preset" in raw and raw["preset"] is not None:
        cfg.display.preset = str(raw["preset"])
    if "cal" in raw and raw["cal"] is not None:
        cfg.calibration.file = _resolve_path(raw["cal"], base_dir)
    if "calkit" in raw and raw["calkit"] is not None:
        cfg.calibration.calkit = _resolve_path(raw["calkit"], base_dir)

    # [sweep]
    sw = raw.get("sweep") or {}
    if not isinstance(sw, dict):
        raise ControlError("invalid_argument", "[sweep] must be a table")
    sw_allowed = {
        "start", "stop", "center", "span", "start_hz", "stop_hz", "center_hz", "span_hz",
        "points", "ifbw", "ifbw_hz", "power", "power_dbm", "dwell_us", "ports",
        "log", "log_sweep", "suppress_peaks", "fixed_power", "harmonic", "averaging", "ref_in", "ref_out", "ref_out_hz",
    }
    if sw.keys() - sw_allowed:
        raise ControlError("invalid_argument", f"unknown [sweep] keys: {', '.join(sorted(sw.keys() - sw_allowed))}")
    if "start" in sw or "start_hz" in sw:
        cfg.sweep.start_hz = parse_frequency(sw.get("start", sw.get("start_hz")))
    if "stop" in sw or "stop_hz" in sw:
        cfg.sweep.stop_hz = parse_frequency(sw.get("stop", sw.get("stop_hz")))
    if "center" in sw or "center_hz" in sw:
        cfg.sweep.center_hz = parse_frequency(sw.get("center", sw.get("center_hz")))
    if "span" in sw or "span_hz" in sw:
        cfg.sweep.span_hz = parse_frequency(sw.get("span", sw.get("span_hz")))
    if "points" in sw:
        cfg.sweep.points = int(sw["points"])
    if "ifbw" in sw or "ifbw_hz" in sw:
        cfg.sweep.ifbw_hz = parse_ifbw(sw.get("ifbw", sw.get("ifbw_hz")))
    if "power" in sw or "power_dbm" in sw:
        cfg.sweep.power_dbm = parse_power_dbm(sw.get("power", sw.get("power_dbm")))
    if "dwell_us" in sw:
        cfg.sweep.dwell_us = int(sw["dwell_us"])
    if "ports" in sw:
        p = sw["ports"]
        if not isinstance(p, list) or not p or any(x not in (1, 2) for x in p):
            raise ControlError("invalid_argument", "sweep.ports must be a non-empty subset of [1, 2]")
        cfg.sweep.excited_ports = tuple(sorted(set(int(x) for x in p)))
    if "log" in sw or "log_sweep" in sw:
        cfg.sweep.log_sweep = bool(sw.get("log", sw.get("log_sweep")))
    if "suppress_peaks" in sw:
        cfg.sweep.suppress_peaks = bool(sw["suppress_peaks"])
    if "fixed_power" in sw:
        cfg.sweep.fixed_power = bool(sw["fixed_power"])
    if "harmonic" in sw:
        cfg.sweep.harmonic = bool(sw["harmonic"])
    if "averaging" in sw:
        cfg.sweep.averaging = int(sw["averaging"])
    if "ref_in" in sw:
        if sw["ref_in"] not in ("internal", "external", "auto"):
            raise ControlError("invalid_argument", "sweep.ref_in must be internal, external or auto")
        cfg.sweep.ref_in = sw["ref_in"]
    if "ref_out" in sw or "ref_out_hz" in sw:
        ro = sw.get("ref_out", sw.get("ref_out_hz"))
        cfg.sweep.ref_out_hz = 0 if str(ro).lower() == "off" else parse_frequency(ro)

    # [calibration]
    cal = raw.get("calibration") or {}
    if not isinstance(cal, dict):
        raise ControlError("invalid_argument", "[calibration] must be a table")
    cal_allowed = {"file", "calkit", "enabled", "adopt_sweep"}
    if cal.keys() - cal_allowed:
        raise ControlError("invalid_argument", f"unknown [calibration] keys: {', '.join(sorted(cal.keys() - cal_allowed))}")
    if "file" in cal:
        cfg.calibration.file = _resolve_path(cal["file"], base_dir)
    if "calkit" in cal:
        cfg.calibration.calkit = _resolve_path(cal["calkit"], base_dir)
    if "enabled" in cal:
        cfg.calibration.enabled = bool(cal["enabled"])
    if "adopt_sweep" in cal:
        if cal["adopt_sweep"] not in ("auto", "always", "never"):
            raise ControlError("invalid_argument", "calibration.adopt_sweep must be auto, always or never")
        cfg.calibration.adopt_sweep = cal["adopt_sweep"]

    # [deembedding]
    de = raw.get("deembedding") or {}
    if not isinstance(de, dict):
        raise ControlError("invalid_argument", "[deembedding] must be a table")
    if "port1_delay" in de:
        cfg.deembedding.port1_delay_s = parse_time_s(de["port1_delay"])
    if "port1_dc_loss_db" in de:
        cfg.deembedding.port1_dc_loss_db = float(de["port1_dc_loss_db"])
    if "port1_loss_db" in de:
        cfg.deembedding.port1_loss_db = float(de["port1_loss_db"])
    if "port1_ref_freq" in de:
        cfg.deembedding.port1_ref_freq_hz = float(parse_frequency(de["port1_ref_freq"]))
    if "port2_delay" in de:
        cfg.deembedding.port2_delay_s = parse_time_s(de["port2_delay"])
    if "port2_dc_loss_db" in de:
        cfg.deembedding.port2_dc_loss_db = float(de["port2_dc_loss_db"])
    if "port2_loss_db" in de:
        cfg.deembedding.port2_loss_db = float(de["port2_loss_db"])
    if "port2_ref_freq" in de:
        cfg.deembedding.port2_ref_freq_hz = float(parse_frequency(de["port2_ref_freq"]))
    if "z0" in de or "z0_ohm" in de:
        cfg.deembedding.z0_ohm = float(de.get("z0", de.get("z0_ohm")))

    # [display]
    disp = raw.get("display") or {}
    if not isinstance(disp, dict):
        raise ControlError("invalid_argument", "[display] must be a table")
    if "charts" in disp:
        cfg.display.charts = list(disp["charts"])
        cfg.display.charts_explicit = True
    if "ref_db" in disp:
        cfg.display.ref_db = float(disp["ref_db"])
    if "range_db" in disp:
        cfg.display.range_db = float(disp["range_db"])
    if "threshold_db" in disp:
        cfg.display.threshold_db = float(disp["threshold_db"])
        cfg.display.threshold_explicit = True
    if "peak_hold" in disp:
        cfg.display.peak_hold = bool(disp["peak_hold"])
    if "auto_fit" in disp:
        cfg.display.auto_fit = bool(disp["auto_fit"])
    if "preset" in disp and disp["preset"] is not None:
        cfg.display.preset = str(disp["preset"])

    return cfg
