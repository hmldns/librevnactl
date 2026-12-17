"""Full 1-port (.s1p) and 2-port (.s2p, S11/S21/S12/S22) Touchstone 1.x reader and writer."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import numpy as np


_SAFE_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SEP_RUN_RE = re.compile(r"[-_]{2,}")


def sanitize_dut_name(name: str) -> str:
    """Normalize a human DUT name into a safe filename token."""
    cleaned = re.sub(r"[\s/\\]+", "-", (name or "").strip())
    cleaned = _SAFE_CHARS_RE.sub("", cleaned)
    cleaned = _SEP_RUN_RE.sub("-", cleaned)
    return cleaned.strip("._-")[:48]


def _compact_freq(hz: float) -> str:
    abs_hz = abs(float(hz))
    if abs_hz >= 1e9:
        return f"{hz / 1e9:.6f}".rstrip("0").rstrip(".") + "G"
    if abs_hz >= 1e6:
        return f"{hz / 1e6:.4f}".rstrip("0").rstrip(".") + "M"
    if abs_hz >= 1e3:
        return f"{hz / 1e3:.3f}".rstrip("0").rstrip(".") + "k"
    return f"{round(hz)}Hz"


def default_filename(
    sweep: dict,
    *,
    ports: int = 2,
    dut_name: str = "",
    source: str = "live",
    now: datetime | None = None,
) -> str:
    """Build `<dut>_<YYYYMMDD-HHMMSS>_<start>-<stop>_<points>pt.<s2p|s1p>`."""
    ext = "s1p" if ports == 1 else "s2p"
    dut = sanitize_dut_name(dut_name)
    src = sanitize_dut_name(source) if source and source != "live" else ""
    if dut and src:
        prefix = f"{dut}_{src}"
    elif dut:
        prefix = dut
    elif src:
        prefix = src
    else:
        prefix = "vna"

    stamp = (now if now is not None else datetime.now()).strftime("%Y%m%d-%H%M%S")
    parts = [prefix, stamp]

    freqs = sweep.get("frequencies_hz") or []
    f0 = sweep.get("start_hz", freqs[0] if freqs else None)
    f1 = sweep.get("stop_hz", freqs[-1] if freqs else None)
    pts = sweep.get("points", len(freqs) if freqs else None)
    if f0 is not None and f1 is not None:
        parts.append(f"{_compact_freq(float(f0))}-{_compact_freq(float(f1))}")
    if pts:
        parts.append(f"{int(pts)}pt")
    return "_".join(parts) + f".{ext}"


def render(
    frequencies,
    s11: np.ndarray,
    s21: np.ndarray | None = None,
    s12: np.ndarray | None = None,
    s22: np.ndarray | None = None,
    *,
    ports: int = 2,
    comments: list[str] | tuple[str, ...] = (),
    z0: float = 50.0,
) -> str:
    """Render `.s1p` (ports=1) or full 4-parameter `.s2p` (ports=2) in Hz RI format."""
    if ports not in (1, 2):
        raise ValueError("ports must be 1 or 2")
    if ports == 2 and (s21 is None or s12 is None or s22 is None):
        raise ValueError("an .s2p file needs S11, S21, S12 and S22")
    lines = [f"! {line}" for line in comments]
    lines.append(f"# HZ S RI R {z0:g}")
    for i, freq in enumerate(frequencies):
        a11 = complex(s11[i])
        row = [f"{float(freq):.12g}", f"{a11.real:.12g}", f"{a11.imag:.12g}"]
        if ports == 2:
            a21, a12, a22 = complex(s21[i]), complex(s12[i]), complex(s22[i])
            row.extend([
                f"{a21.real:.12g}", f"{a21.imag:.12g}",
                f"{a12.real:.12g}", f"{a12.imag:.12g}",
                f"{a22.real:.12g}", f"{a22.imag:.12g}",
            ])
        lines.append(" ".join(row))
    return "\n".join(lines) + "\n"


def write(path: Path | str, *args, overwrite: bool = False, **kwargs) -> Path:
    dest = Path(path)
    expected = ".s1p" if kwargs.get("ports", 2) == 1 else ".s2p"
    if dest.suffix.lower() != expected:
        raise ValueError(f"file name must end in {expected}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if overwrite else "x"
    with dest.open(mode, encoding="utf-8") as target:
        target.write(render(*args, **kwargs))
    return dest


def read(path: Path | str) -> dict:
    """Parse a 1- or 2-port Touchstone 1.x file in any unit (Hz/kHz/MHz/GHz) and format (RI/MA/DB)."""
    src = Path(path)
    ports = {".s1p": 1, ".s2p": 2}.get(src.suffix.lower())
    if ports is None:
        raise ValueError("only .s1p and .s2p files are supported")
    unit, fmt, z0 = 1e9, "MA", 50.0
    numbers: list[float] = []
    for raw in src.read_text(encoding="utf-8").splitlines():
        line = raw.split("!", 1)[0].strip()
        if not line:
            continue
        if line.startswith("#"):
            words = line[1:].upper().split()
            for idx, word in enumerate(words):
                if word in ("HZ", "KHZ", "MHZ", "GHZ"):
                    unit = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}[word]
                elif word in ("RI", "MA", "DB"):
                    fmt = word
                elif word == "R" and idx + 1 < len(words):
                    z0 = float(words[idx + 1])
            continue
        numbers.extend(float(x) for x in line.split())
    width = 1 + 2 * ports * ports
    if not numbers or len(numbers) % width:
        raise ValueError(f"{src.name}: expected rows of {width} numbers")
    table = np.asarray(numbers, dtype=float).reshape(-1, width)

    def pair(a, b):
        if fmt == "RI":
            return np.ascontiguousarray(a + 1j * b, dtype=np.complex128)
        mag = 10.0 ** (a / 20.0) if fmt == "DB" else a
        return np.ascontiguousarray(mag * np.exp(1j * np.radians(b)), dtype=np.complex128)

    out = {
        "frequencies_hz": np.ascontiguousarray(table[:, 0] * unit, dtype=np.float64),
        "s11": pair(table[:, 1], table[:, 2]),
        "z0": z0,
        "ports": ports,
    }
    if ports == 2:
        # Touchstone 2-port column order: freq S11 S21 S12 S22
        out["s21"] = pair(table[:, 3], table[:, 4])
        out["s12"] = pair(table[:, 5], table[:, 6])
        out["s22"] = pair(table[:, 7], table[:, 8])
    else:
        out["s21"] = out["s12"] = out["s22"] = None
    return out
