"""Presets, LibreVNA format-3 .cal files, and .calkit files."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import tomllib

from .errors import ControlError
from .protocol import format_frequency, parse_frequency, parse_ifbw, parse_power_dbm, parse_time_s, utc_now

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SETUP_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
CHARTS = (
    "smith", "s11_db", "swr", "s21_db", "s12_db", "s22_db",
    "s11_phase", "s21_phase", "impedance", "group_delay", "tdr",
)

BUILTIN_PRESETS: dict[str, dict] = {
    "full-span": {
        "description": "Full LibreVNA fundamental span (100 kHz–6 GHz, 2-port)",
        "sweep": {"start_hz": 100_000, "stop_hz": 6_000_000_000, "points": 501, "ifbw_hz": 5000, "power_dbm": -10.0, "excited_ports": [1, 2]},
        "view": {"charts": ["s11_db", "s21_db", "smith"]},
    },
    "antenna-5g8": {
        "description": "5.8 GHz antenna & band match (5.6–6.0 GHz, 501 pts, -10 dB limit)",
        "sweep": {"start_hz": 5_600_000_000, "stop_hz": 6_000_000_000, "points": 501, "ifbw_hz": 1000, "power_dbm": -10.0, "excited_ports": [1, 2]},
        "view": {"charts": ["smith", "s11_db", "swr", "impedance"], "threshold_db": -10.0},
    },
    "antenna-2g4": {
        "description": "2.4 GHz ISM / Wi-Fi antenna match (2.3–2.6 GHz, 301 pts)",
        "sweep": {"start_hz": 2_300_000_000, "stop_hz": 2_600_000_000, "points": 301, "ifbw_hz": 1000, "power_dbm": -10.0, "excited_ports": [1, 2]},
        "view": {"charts": ["smith", "s11_db", "swr", "impedance"], "threshold_db": -10.0},
    },
    "ism-915": {
        "description": "868/915 MHz ISM antenna match (840–960 MHz, 301 pts)",
        "sweep": {"start_hz": 840_000_000, "stop_hz": 960_000_000, "points": 301, "ifbw_hz": 1000, "power_dbm": -10.0, "excited_ports": [1, 2]},
        "view": {"charts": ["smith", "s11_db", "swr", "impedance"], "threshold_db": -10.0},
    },
    "filter-2port": {
        "description": "Full 2-port filter characterization (S21, S11, S22, group delay)",
        "sweep": {"start_hz": 1_000_000, "stop_hz": 6_000_000_000, "points": 501, "ifbw_hz": 1000, "power_dbm": -10.0, "excited_ports": [1, 2]},
        "view": {"charts": ["s21_db", "s11_db", "s22_db", "group_delay"]},
    },
    "coax-tdr": {
        "description": "Harmonic lowpass TDR: 1.65 cm resolution, 13.2 m range at vf=0.66",
        "sweep": {"start_hz": 7_500_000, "stop_hz": 6_000_000_000, "points": 800, "ifbw_hz": 5000, "power_dbm": -10.0, "excited_ports": [1]},
        "view": {"charts": ["tdr", "s11_db", "smith"], "tdr": {"mode": "lowpass_step", "velocity_factor": 0.66, "window": "hann"}},
    },
    "coax-tdr-long": {
        "description": "Long cable TDR: 99 m range, ~12 cm resolution at vf=0.66",
        "sweep": {"start_hz": 1_000_000, "stop_hz": 801_000_000, "points": 801, "ifbw_hz": 5000, "power_dbm": -10.0, "excited_ports": [1]},
        "view": {"charts": ["tdr", "s11_db"], "tdr": {"mode": "lowpass_step", "velocity_factor": 0.66, "window": "hann"}},
    },
}


def check_name(name) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ControlError("invalid_argument", "names must be 1-128 letters, digits, '.', '_' or '-'")
    return name


def sanitize_setup_name(setup: str | None) -> str:
    """Turn a free-form calibration setup label into a clean filename slug (spaces -> '_')."""
    if not setup:
        return ""
    cleaned = _SETUP_SAFE_RE.sub("_", setup.strip()).strip(".-_")
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned[:48]


def default_cal_filename(
    cal_type: str,
    ports: list[int] | tuple[int, ...],
    start_hz: float,
    stop_hz: float,
    points: int,
    *,
    setup_name: str = "",
) -> str:
    """Build a descriptive default `.cal` filename including optional setup slug and sweep grid."""
    slug = sanitize_setup_name(setup_name)
    ports_s = "".join(str(int(p)) for p in (ports or [1, 2]))
    f0 = format_frequency(float(start_hz), 2).replace(".", "_")
    f1 = format_frequency(float(stop_hz), 2).replace(".", "_")
    base = f"{cal_type or 'SOLT'}_{ports_s}_{f0}-{f1}_{int(points)}pt.cal"
    return f"{slug}_{base}" if slug else base


def extract_cal_metadata(raw_or_text: dict | str) -> tuple[str, dict | None]:
    """Extract optional `librevnactl` setup name and calibration params from a format-3 `.cal` JSON."""
    raw = json.loads(raw_or_text) if isinstance(raw_or_text, str) else raw_or_text
    if not isinstance(raw, dict):
        return "", None
    meta = raw.get("librevnactl")
    setup = ""
    params = None
    if isinstance(meta, dict):
        if isinstance(meta.get("setup"), str):
            setup = meta["setup"].strip()
        if isinstance(meta.get("params"), dict):
            params = dict(meta["params"])
    if not setup:
        calkit = raw.get("calkit")
        if isinstance(calkit, dict):
            desc = str(calkit.get("Description") or "").strip()
            if " | " in desc:
                head = desc.split(" | ", 1)[0].strip()
                if head and not head.lower().startswith("default calibration kit"):
                    setup = head
            elif desc.startswith("Setup: "):
                setup = desc.removeprefix("Setup: ").strip()
    return setup, params


def embed_cal_metadata(
    cal_json: str,
    *,
    setup: str = "",
    params: dict | None = None,
    prev_setup: str = "",
    indent: int = 1,
) -> str:
    """Attach optional setup name and calibration parameters to format-3 `.cal` JSON cleanly.

    Preserves 100% LibreVNA-GUI format-3 compatibility: standard keys remain untouched,
    `calkit.Description` reflects the current setup name cleanly (replacing any previous
    setup prefix rather than stacking), and structured params live under the optional
    `librevnactl` metadata key (ignored by upstream LibreVNA-GUI on load).
    """
    setup_clean = (setup or "").strip()
    prev_clean = (prev_setup or "").strip()
    raw = json.loads(cal_json)
    existing_meta = raw.get("librevnactl") if isinstance(raw.get("librevnactl"), dict) else {}
    old_setup = prev_clean or (str(existing_meta.get("setup") or "").strip())

    calkit = raw.get("calkit")
    if isinstance(calkit, dict):
        desc = str(calkit.get("Description") or "").strip()
        if old_setup:
            if desc.startswith(f"{old_setup} | "):
                desc = desc[len(old_setup) + 3 :].strip()
            elif desc == f"Setup: {old_setup}":
                desc = ""
        elif desc.startswith("Setup: ") and " | " not in desc:
            desc = ""
        if setup_clean:
            if not desc:
                calkit["Description"] = f"Setup: {setup_clean}"
            elif not desc.startswith(f"{setup_clean} | ") and desc != f"Setup: {setup_clean}":
                calkit["Description"] = f"{setup_clean} | {desc}"
        else:
            calkit["Description"] = desc

    meta: dict = {}
    if setup_clean:
        meta["setup"] = setup_clean
    if params:
        meta["params"] = params
    if meta:
        raw["librevnactl"] = meta
    else:
        raw.pop("librevnactl", None)
    return json.dumps(raw, indent=indent if indent >= 0 else None, allow_nan=False)


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "librevnactl"


def data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "librevnactl"


def _write_text_atomic(path: Path, text: str, *, replace: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    staged.write_text(text, encoding="utf-8")
    if replace:
        os.replace(staged, path)
    else:
        try:
            os.link(staged, path)
        except FileExistsError as exc:
            raise ControlError("exists", f"{path.name} already exists; pass replace=true or choose another name") from exc
        finally:
            staged.unlink(missing_ok=True)


_BARE_TOML_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
_TOML_HEADER = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
_TOML_SEG = re.compile(r'\s*(?:"((?:[^"\\]|\\.)*)"|\'([^\']*)\'|([A-Za-z0-9_-]+))\s*(?:\.|$)')


def _toml_key(name: str) -> str:
    return name if _BARE_TOML_KEY.fullmatch(name) else json.dumps(name)


def _toml_val(val) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return repr(val) if math.isfinite(val) else "0.0"
    if isinstance(val, str):
        return json.dumps(val)
    if isinstance(val, (list, tuple)):
        return "[" + ", ".join(_toml_val(x) for x in val) + "]"
    return json.dumps(str(val))


def _toml_freq(hz: int | float) -> str:
    iv = int(round(hz))
    for scale, sfx in ((1_000_000_000, "G"), (1_000_000, "M"), (1_000, "k")):
        if iv > 0 and iv % (scale // 1000 if scale >= 1_000_000 else scale) == 0:
            q = iv / scale
            text = f"{q:.6f}".rstrip("0").rstrip(".")
            if parse_frequency(f"{text}{sfx}") == iv:
                return _toml_val(f"{text}{sfx}")
    return str(iv)


def _parse_toml_header(line: str) -> list[str] | None:
    m = _TOML_HEADER.match(line)
    if not m:
        return None
    body = m.group(1).strip()
    parts: list[str] = []
    pos = 0
    while pos < len(body):
        sm = _TOML_SEG.match(body, pos)
        if not sm:
            return None
        if sm.group(1) is not None:
            parts.append(bytes(sm.group(1), "utf-8").decode("unicode_escape"))
        elif sm.group(2) is not None:
            parts.append(sm.group(2))
        else:
            parts.append(sm.group(3))
        pos = sm.end()
    return parts


def _strip_preset_block(text: str, name: str) -> str:
    """Remove `[presets.<name>]` and any subtables while preserving all other comments/sections."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    skipping = False
    for line in lines:
        hdr = _parse_toml_header(line)
        if hdr is not None:
            skipping = len(hdr) >= 2 and hdr[0] == "presets" and hdr[1] == name
        if not skipping:
            out.append(line)
    cleaned = "".join(out).rstrip()
    return (cleaned + "\n") if cleaned else ""


def _render_preset_toml(name: str, data: dict) -> str:
    lines = [f"[presets.{_toml_key(name)}]"]
    if data.get("description"):
        lines.append(f"description = {_toml_val(str(data['description']))}")
    sw = data.get("sweep") or {}
    if sw.get("start_hz") is not None:
        lines.append(f"start = {_toml_freq(sw['start_hz'])}")
    if sw.get("stop_hz") is not None:
        lines.append(f"stop = {_toml_freq(sw['stop_hz'])}")
    if sw.get("points") is not None:
        lines.append(f"points = {int(sw['points'])}")
    if sw.get("ifbw_hz") is not None:
        lines.append(f"ifbw = {_toml_freq(sw['ifbw_hz'])}")
    if sw.get("power_dbm") is not None:
        lines.append(f"power_dbm = {_toml_val(float(sw['power_dbm']))}")
    if sw.get("dwell_us"):
        lines.append(f"dwell_us = {int(sw['dwell_us'])}")
    if sw.get("excited_ports") is not None:
        lines.append(f"ports = {_toml_val([int(p) for p in sw['excited_ports']])}")
    for key in ("log_sweep", "suppress_peaks", "fixed_power", "harmonic"):
        if sw.get(key) is not None:
            lines.append(f"{key} = {_toml_val(bool(sw[key]))}")
    avg = data.get("averaging") if data.get("averaging") is not None else sw.get("averaging")
    if avg is not None:
        lines.append(f"averaging = {int(avg)}")
    if sw.get("ref_in") and sw["ref_in"] != "internal":
        lines.append(f"ref_in = {_toml_val(str(sw['ref_in']))}")
    if sw.get("ref_out_hz"):
        lines.append(f"ref_out_hz = {int(sw['ref_out_hz'])}")

    view = data.get("view") or {}
    if view.get("charts"):
        lines.append(f"charts = {_toml_val(list(view['charts']))}")
    if view.get("threshold_db") is not None:
        lines.append(f"threshold_db = {_toml_val(float(view['threshold_db']))}")

    cal = data.get("calibration") or {}
    if cal.get("file"):
        lines.append(f"cal = {_toml_val(str(cal['file']))}")
        lines.append(f"cal_enabled = {_toml_val(bool(cal.get('enabled', True)))}")

    de = data.get("deembedding") or {}
    p1 = de.get("port1") or {}
    p2 = de.get("port2") or {}
    has_de = (
        any(abs(float(p1.get(k, 0.0))) > 1e-18 for k in ("delay_s", "dc_loss_db", "loss_db"))
        or any(abs(float(p2.get(k, 0.0))) > 1e-18 for k in ("delay_s", "dc_loss_db", "loss_db"))
        or abs(float(de.get("z0_ohm", 50.0)) - 50.0) > 1e-9
    )
    if has_de:
        lines.append(f"[presets.{_toml_key(name)}.deembedding]")
        for pkey, pd in (("port1", p1), ("port2", p2)):
            if abs(float(pd.get("delay_s", 0.0))) > 1e-18:
                lines.append(f"{pkey}_delay_s = {_toml_val(float(pd['delay_s']))}")
            if abs(float(pd.get("dc_loss_db", 0.0))) > 1e-18:
                lines.append(f"{pkey}_dc_loss_db = {_toml_val(float(pd['dc_loss_db']))}")
            if abs(float(pd.get("loss_db", 0.0))) > 1e-18:
                lines.append(f"{pkey}_loss_db = {_toml_val(float(pd['loss_db']))}")
            if abs(float(pd.get("ref_freq_hz", 0.0))) > 1e-9:
                lines.append(f"{pkey}_ref_freq_hz = {_toml_val(float(pd['ref_freq_hz']))}")
        if abs(float(de.get("z0_ohm", 50.0)) - 50.0) > 1e-9:
            lines.append(f"z0_ohm = {_toml_val(float(de['z0_ohm']))}")
    return "\n".join(lines) + "\n"


def _normalize_toml_preset(name: str, tbl: dict) -> dict:
    """Convert a `[presets.<name>]` TOML table into the canonical internal preset dict."""
    sw_in = tbl.get("sweep") if isinstance(tbl.get("sweep"), dict) else {}
    sw: dict = {}
    raw_start = tbl.get("start", tbl.get("start_hz", sw_in.get("start", sw_in.get("start_hz"))))
    raw_stop = tbl.get("stop", tbl.get("stop_hz", sw_in.get("stop", sw_in.get("stop_hz"))))
    if raw_start is not None:
        sw["start_hz"] = parse_frequency(raw_start)
    if raw_stop is not None:
        sw["stop_hz"] = parse_frequency(raw_stop)
    raw_pts = tbl.get("points", sw_in.get("points"))
    if raw_pts is not None:
        sw["points"] = int(raw_pts)
    raw_ifbw = tbl.get("ifbw", tbl.get("ifbw_hz", sw_in.get("ifbw", sw_in.get("ifbw_hz"))))
    if raw_ifbw is not None:
        sw["ifbw_hz"] = parse_ifbw(raw_ifbw)
    raw_pwr = tbl.get("power", tbl.get("power_dbm", sw_in.get("power", sw_in.get("power_dbm"))))
    if raw_pwr is not None:
        sw["power_dbm"] = parse_power_dbm(raw_pwr)
    raw_dwell = tbl.get("dwell_us", sw_in.get("dwell_us"))
    if raw_dwell is not None:
        sw["dwell_us"] = int(raw_dwell)
    raw_ports = tbl.get("ports", tbl.get("excited_ports", sw_in.get("ports", sw_in.get("excited_ports"))))
    if raw_ports is not None:
        sw["excited_ports"] = [int(p) for p in raw_ports]
    for src, dst in (
        ("log", "log_sweep"), ("log_sweep", "log_sweep"),
        ("suppress_peaks", "suppress_peaks"), ("fixed_power", "fixed_power"), ("harmonic", "harmonic"),
    ):
        val = tbl.get(src, sw_in.get(src))
        if val is not None:
            sw[dst] = bool(val)
    raw_avg = tbl.get("averaging", sw_in.get("averaging"))
    if raw_avg is not None:
        sw["averaging"] = int(raw_avg)
    raw_ref_in = tbl.get("ref_in", sw_in.get("ref_in"))
    if raw_ref_in is not None:
        sw["ref_in"] = str(raw_ref_in)
    raw_ref_out = tbl.get("ref_out_hz", tbl.get("ref_out", sw_in.get("ref_out_hz")))
    if raw_ref_out is not None:
        sw["ref_out_hz"] = 0 if str(raw_ref_out).lower() == "off" else parse_frequency(raw_ref_out)

    view = dict(tbl.get("view") or {}) if isinstance(tbl.get("view"), dict) else {}
    if "charts" in tbl and isinstance(tbl["charts"], list):
        view["charts"] = list(tbl["charts"])
    if "threshold_db" in tbl:
        view["threshold_db"] = float(tbl["threshold_db"])

    out: dict = {
        "name": name,
        "builtin": False,
        "source": "config.toml",
        "description": str(tbl.get("description") or "saved in config.toml"),
        "sweep": sw,
        "view": view,
    }
    if raw_avg is not None:
        out["averaging"] = int(raw_avg)
    cal_file = tbl.get("cal") or (tbl.get("calibration") or {}).get("file")
    if cal_file:
        out["calibration"] = {
            "file": str(cal_file),
            "enabled": bool(tbl.get("cal_enabled", (tbl.get("calibration") or {}).get("enabled", True))),
        }
    if isinstance(tbl.get("deembedding"), dict):
        de_in = tbl["deembedding"]
        de: dict = {
            "port1": {"delay_s": 0.0, "dc_loss_db": 0.0, "loss_db": 0.0, "ref_freq_hz": 0.0},
            "port2": {"delay_s": 0.0, "dc_loss_db": 0.0, "loss_db": 0.0, "ref_freq_hz": 0.0},
            "z0_ohm": float(de_in.get("z0_ohm", de_in.get("z0", 50.0))),
        }
        for pkey in ("port1", "port2"):
            if f"{pkey}_delay_s" in de_in:
                de[pkey]["delay_s"] = float(de_in[f"{pkey}_delay_s"])
            elif f"{pkey}_delay" in de_in:
                de[pkey]["delay_s"] = parse_time_s(de_in[f"{pkey}_delay"])
            for fld in ("dc_loss_db", "loss_db", "ref_freq_hz"):
                if f"{pkey}_{fld}" in de_in:
                    de[pkey][fld] = float(de_in[f"{pkey}_{fld}"])
        out["deembedding"] = de
    return out


class Library:
    def __init__(
        self,
        presets: Path | None = None,
        calibrations: Path | None = None,
        calkits: Path | None = None,
        config_file: Path | None = None,
    ):
        self.presets_dir = presets or (config_dir() / "presets")
        self.config_file = config_file or ((presets.parent / "config.toml") if presets is not None else (config_dir() / "config.toml"))
        self.calibrations_dir = calibrations or (data_dir() / "calibrations")
        self.calkits_dir = calkits or (data_dir() / "calkits")

    # -- presets (stored in global config.toml [presets.<name>] + legacy presets/*.json) --

    def _config_presets(self) -> dict[str, dict]:
        if not self.config_file.is_file():
            return {}
        try:
            raw = tomllib.loads(self.config_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
        sec = raw.get("presets")
        if not isinstance(sec, dict):
            return {}
        out: dict[str, dict] = {}
        for pname, tbl in sec.items():
            if isinstance(tbl, dict):
                try:
                    out[pname] = _normalize_toml_preset(pname, tbl)
                except Exception as exc:
                    out[pname] = {"name": pname, "builtin": False, "source": "config.toml", "error": str(exc)}
        return out

    def presets(self) -> list[dict]:
        by_name: dict[str, dict] = {
            name: {"name": name, "builtin": True, **preset}
            for name, preset in BUILTIN_PRESETS.items()
        }
        if self.presets_dir.is_dir():
            for path in sorted(self.presets_dir.glob("*.json")):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    by_name[path.stem] = {**data, "name": path.stem, "builtin": False, "source": "presets"}
                except Exception as exc:
                    by_name[path.stem] = {"name": path.stem, "builtin": False, "error": str(exc)}
        for pname, item in self._config_presets().items():
            by_name[pname] = item
        # Show user-saved presets first, then built-ins
        users = [v for v in by_name.values() if not v.get("builtin")]
        builtins = [v for v in by_name.values() if v.get("builtin")]
        return users + builtins

    def preset(self, name: str) -> dict:
        check_name(name)
        cfg_presets = self._config_presets()
        if name in cfg_presets:
            return cfg_presets[name]
        path = self.presets_dir / f"{name}.json"
        if path.is_file():
            return {**json.loads(path.read_text(encoding="utf-8")), "name": name, "builtin": False}
        if name in BUILTIN_PRESETS:
            return {"name": name, "builtin": True, **BUILTIN_PRESETS[name]}
        raise ControlError("not_found", f"no preset named {name!r}")

    def save_preset(self, name: str, preset: dict, *, replace: bool = False) -> dict:
        check_name(name)
        existing_text = self.config_file.read_text(encoding="utf-8") if self.config_file.is_file() else ""
        if existing_text:
            try:
                parsed = tomllib.loads(existing_text)
            except Exception as exc:
                raise ControlError("invalid_argument", f"cannot parse {self.config_file}: {exc}") from exc
            if not replace and isinstance(parsed.get("presets"), dict) and name in parsed["presets"]:
                raise ControlError("exists", f"preset {name!r} already exists in {self.config_file}; pass replace=true")
        data = {**preset, "created_utc": utc_now()}
        data.pop("name", None)
        data.pop("builtin", None)
        base = _strip_preset_block(existing_text, name)
        block = _render_preset_toml(name, data)
        combined = (base + "\n" + block) if base else block
        try:
            tomllib.loads(combined)
        except Exception as exc:
            raise ControlError("invalid_argument", f"generated invalid TOML for preset {name!r}: {exc}") from exc
        _write_text_atomic(self.config_file, combined, replace=True)
        # Remove any stale legacy JSON shadow with the same name
        (self.presets_dir / f"{name}.json").unlink(missing_ok=True)
        return {**self.preset(name), "saved_to": str(self.config_file)}

    def delete_preset(self, name: str) -> None:
        check_name(name)
        removed = False
        if self.config_file.is_file():
            text = self.config_file.read_text(encoding="utf-8")
            parsed = tomllib.loads(text) if text.strip() else {}
            if isinstance(parsed.get("presets"), dict) and name in parsed["presets"]:
                new_text = _strip_preset_block(text, name)
                if new_text:
                    tomllib.loads(new_text)
                _write_text_atomic(self.config_file, new_text, replace=True)
                removed = True
        legacy = self.presets_dir / f"{name}.json"
        if legacy.is_file():
            legacy.unlink()
            removed = True
        if not removed:
            raise ControlError("not_found", f"no user preset named {name!r}")

    # -- LibreVNA format-3 calibrations (.cal) -------------------------------------------

    def _cal_search_dirs(self) -> list[Path]:
        dirs = [self.calibrations_dir]
        local = Path.cwd() / "calibrations"
        if local.is_dir() and local.resolve() != self.calibrations_dir.resolve():
            dirs.append(local)
        return dirs

    def calibrations(self) -> list[dict]:
        items: list[dict] = []
        seen: set[str] = set()
        lib_dir = self.calibrations_dir.resolve()
        for folder in self._cal_search_dirs():
            if not folder.is_dir():
                continue
            in_lib = folder.resolve() == lib_dir
            for path in sorted(folder.glob("*.cal")):
                if path.stem in seen:
                    continue
                seen.add(path.stem)
                entry = self._summarize_cal_file(path)
                entry["in_library"] = in_lib
                items.append(entry)
        return items

    @staticmethod
    def _summarize_cal_file(path: Path) -> dict:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            meas = raw.get("measurements") or []
            start_hz = stop_hz = None
            n_pts = 0
            for m in meas:
                pts = (m.get("data") or {}).get("points") or []
                if pts:
                    f0, f1 = pts[0].get("frequency"), pts[-1].get("frequency")
                    start_hz = f0 if start_hz is None else max(start_hz, f0)
                    stop_hz = f1 if stop_hz is None else min(stop_hz, f1)
                    n_pts = max(n_pts, len(pts))
            setup, params = extract_cal_metadata(raw)
            calkit = raw.get("calkit") if isinstance(raw.get("calkit"), dict) else {}
            return {
                "name": path.stem,
                "path": str(path),
                "format": raw.get("format"),
                "type": raw.get("type"),
                "ports": raw.get("ports") or [],
                "device": raw.get("device") or "",
                "start_hz": start_hz,
                "stop_hz": stop_hz,
                "points": n_pts,
                "measurements": len(meas),
                "setup": setup,
                "params": params,
                "calkit_manufacturer": str(calkit.get("Manufacturer") or ""),
                "calkit_description": str(calkit.get("Description") or ""),
            }
        except Exception as exc:
            return {"name": path.stem, "path": str(path), "error": str(exc)}

    def resolve_cal_path(self, name_or_path: str | Path) -> Path:
        candidate = Path(os.path.expanduser(str(name_or_path)))
        if candidate.is_file():
            return candidate.resolve()
        stem = str(name_or_path).removesuffix(".cal")
        check_name(stem)
        for folder in self._cal_search_dirs():
            p = folder / f"{stem}.cal"
            if p.is_file():
                return p.resolve()
        raise ControlError("not_found", f"calibration not found: {name_or_path!r}")

    def save_cal_json(self, name_or_path: str | Path, json_text: str, *, replace: bool = False) -> Path:
        raw = str(name_or_path)
        if "/" in raw or raw.endswith(".cal"):
            dest = Path(os.path.expanduser(raw))
            if dest.suffix.lower() != ".cal":
                dest = dest.with_suffix(".cal")
            if not dest.is_absolute():
                dest = (self.calibrations_dir / dest.name) if "/" not in raw else dest.resolve()
        else:
            check_name(raw)
            dest = self.calibrations_dir / f"{raw}.cal"
        _write_text_atomic(dest, json_text.rstrip() + "\n", replace=replace)
        return dest

    def delete_calibration(self, name: str) -> None:
        check_name(name.removesuffix(".cal"))
        path = self.calibrations_dir / f"{name.removesuffix('.cal')}.cal"
        if not path.is_file():
            raise ControlError("not_found", f"no calibration named {name!r} in {self.calibrations_dir}")
        path.unlink()

    # -- calkits (.calkit) ---------------------------------------------------------------

    def calkits(self) -> list[dict]:
        items: list[dict] = []
        if self.calkits_dir.is_dir():
            for path in sorted(self.calkits_dir.glob("*.calkit")):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    items.append({
                        "name": path.stem,
                        "path": str(path),
                        "manufacturer": raw.get("Manufacturer", ""),
                        "description": raw.get("Description", ""),
                        "standards": len(raw.get("standards") or []),
                    })
                except Exception as exc:
                    items.append({"name": path.stem, "path": str(path), "error": str(exc)})
        return items

    def resolve_calkit_path(self, name_or_path: str | Path) -> Path:
        candidate = Path(os.path.expanduser(str(name_or_path)))
        if candidate.is_file():
            return candidate.resolve()
        stem = str(name_or_path).removesuffix(".calkit")
        check_name(stem)
        p = self.calkits_dir / f"{stem}.calkit"
        if p.is_file():
            return p.resolve()
        raise ControlError("not_found", f"calkit not found: {name_or_path!r}")
