"""Python interface to the compiled LibreVNA C++17 math core + 2-port RF analysis helpers."""
from __future__ import annotations

import ctypes
import json
import math
from pathlib import Path
import threading

import numpy as np

from .errors import ControlError

Z0 = 50.0
EPS = 1e-15

_INTERP_NAMES = {
    0: "none",
    1: "exact",
    2: "exact",
    3: "interpolated",
    4: "extrapolated",
}

_TDR_MODES = {"bandpass": 0, "lowpass_impulse": 1, "lowpass_step": 2}
_TDR_WINDOWS = {"rectangular": 0, "none": 0, "hamming": 1, "hann": 2, "blackman": 3, "gaussian": 4, "kaiser": 5}

_LIB_LOCK = threading.Lock()
_LIB = None


def _find_library_path() -> Path:
    pkg_dir = Path(__file__).resolve().parent
    # 1. Built by setuptools Extension inside package dir
    for candidate in sorted(pkg_dir.glob("_librevna_math*.so")):
        return candidate
    # 2. Built by CMake in native/build
    cmake_so = pkg_dir.parent / "native" / "build" / "liblibrevna_math.so"
    if cmake_so.is_file():
        return cmake_so
    raise ControlError(
        "missing_dependency",
        "compiled C++17 math library (_librevna_math*.so / liblibrevna_math.so) not found; "
        "run `make dev` or `cmake --build native/build`",
    )


def _lib() -> ctypes.CDLL:
    global _LIB
    if _LIB is not None:
        return _LIB
    with _LIB_LOCK:
        if _LIB is not None:
            return _LIB
        so_path = _find_library_path()
        lib = ctypes.CDLL(str(so_path))

        c_dp = ctypes.POINTER(ctypes.c_double)
        c_up = ctypes.POINTER(ctypes.c_uint)
        c_vp = ctypes.c_void_p

        lib.lvna_last_error.argtypes = []
        lib.lvna_last_error.restype = ctypes.c_char_p
        lib.lvna_free_string.argtypes = [ctypes.c_void_p]
        lib.lvna_free_string.restype = None

        lib.lvna_cal_create.argtypes = []
        lib.lvna_cal_create.restype = c_vp
        lib.lvna_cal_destroy.argtypes = [c_vp]
        lib.lvna_cal_destroy.restype = None

        lib.lvna_cal_from_json.argtypes = [c_vp, ctypes.c_char_p]
        lib.lvna_cal_from_json.restype = ctypes.c_int
        lib.lvna_cal_to_json.argtypes = [c_vp, ctypes.c_int]
        lib.lvna_cal_to_json.restype = ctypes.c_void_p

        lib.lvna_cal_set_calkit_json.argtypes = [c_vp, ctypes.c_char_p]
        lib.lvna_cal_set_calkit_json.restype = ctypes.c_int
        lib.lvna_cal_get_calkit_json.argtypes = [c_vp, ctypes.c_int]
        lib.lvna_cal_get_calkit_json.restype = ctypes.c_void_p
        lib.lvna_cal_set_device.argtypes = [c_vp, ctypes.c_char_p]
        lib.lvna_cal_set_device.restype = ctypes.c_int
        lib.lvna_cal_clear_measurements.argtypes = [c_vp]
        lib.lvna_cal_clear_measurements.restype = ctypes.c_int

        lib.lvna_cal_set_oneport.argtypes = [
            c_vp, ctypes.c_char_p, ctypes.c_uint, ctypes.c_uint64, ctypes.c_int64,
            c_dp, c_dp, ctypes.c_size_t, ctypes.c_int,
        ]
        lib.lvna_cal_set_oneport.restype = ctypes.c_int

        lib.lvna_cal_set_twoport.argtypes = [
            c_vp, ctypes.c_char_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint64, ctypes.c_int64, ctypes.c_int,
            c_dp, c_dp, c_dp, c_dp, c_dp, ctypes.c_size_t, ctypes.c_int,
        ]
        lib.lvna_cal_set_twoport.restype = ctypes.c_int

        lib.lvna_cal_set_isolation_2port.argtypes = [
            c_vp, ctypes.c_int64, c_dp, c_dp, c_dp, ctypes.c_size_t,
        ]
        lib.lvna_cal_set_isolation_2port.restype = ctypes.c_int

        lib.lvna_cal_set_solr_options.argtypes = [c_vp, ctypes.c_double, ctypes.c_int]
        lib.lvna_cal_set_solr_options.restype = ctypes.c_int
        lib.lvna_cal_compute.argtypes = [c_vp, ctypes.c_char_p, c_up, ctypes.c_size_t]
        lib.lvna_cal_compute.restype = ctypes.c_int
        lib.lvna_cal_info_json.argtypes = [c_vp]
        lib.lvna_cal_info_json.restype = ctypes.c_void_p
        lib.lvna_cal_error_terms_json.argtypes = [c_vp]
        lib.lvna_cal_error_terms_json.restype = ctypes.c_void_p
        lib.lvna_cal_interpolation.argtypes = [c_vp, c_dp, ctypes.c_size_t]
        lib.lvna_cal_interpolation.restype = ctypes.c_int
        lib.lvna_cal_correct_2port.argtypes = [c_vp, c_dp, c_dp, c_dp, c_dp, c_dp, ctypes.c_size_t]
        lib.lvna_cal_correct_2port.restype = ctypes.c_int

        lib.lvna_port_extension_apply_2port.argtypes = [
            ctypes.c_uint, ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
            c_dp, c_dp, c_dp, c_dp, c_dp, ctypes.c_size_t,
        ]
        lib.lvna_port_extension_apply_2port.restype = ctypes.c_int
        lib.lvna_port_extension_autofit.argtypes = [
            c_dp, c_dp, c_dp, ctypes.c_size_t, c_dp, c_dp, c_dp, c_dp,
        ]
        lib.lvna_port_extension_autofit.restype = ctypes.c_int

        lib.lvna_impedance_renorm_2port.argtypes = [
            ctypes.c_double, ctypes.c_double, c_dp, c_dp, c_dp, c_dp, ctypes.c_size_t,
        ]
        lib.lvna_impedance_renorm_2port.restype = ctypes.c_int

        lib.lvna_tdr_json.argtypes = [
            c_dp, c_dp, ctypes.c_size_t, ctypes.c_int, ctypes.c_int,
            ctypes.c_double, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_double, ctypes.c_double,
        ]
        lib.lvna_tdr_json.restype = ctypes.c_void_p

        lib.lvna_group_delay.argtypes = [c_dp, c_dp, ctypes.c_size_t, ctypes.c_uint, c_dp]
        lib.lvna_group_delay.restype = ctypes.c_int

        _LIB = lib
        return lib


def _last_error() -> str:
    msg = _lib().lvna_last_error()
    return msg.decode("utf-8", "replace") if msg else "native math error"


def _take_c_string(ptr: int | None) -> str:
    if not ptr:
        raise ControlError("calibration_error", _last_error())
    try:
        return ctypes.cast(ptr, ctypes.c_char_p).value.decode("utf-8")
    finally:
        _lib().lvna_free_string(ptr)


def _as_f64_ptr(arr: np.ndarray) -> tuple[np.ndarray, ctypes.POINTER(ctypes.c_double)]:
    c = np.ascontiguousarray(arr, dtype=np.float64)
    return c, c.ctypes.data_as(ctypes.POINTER(ctypes.c_double))


def _as_c128_ptr(arr: np.ndarray | None) -> tuple[np.ndarray | None, ctypes.POINTER(ctypes.c_double)]:
    if arr is None:
        return None, ctypes.POINTER(ctypes.c_double)()
    c = np.ascontiguousarray(arr, dtype=np.complex128)
    return c, c.ctypes.data_as(ctypes.POINTER(ctypes.c_double))


class NativeCalibration:
    """Thread-safe wrapper around the compiled C++17 LibreVNA Calibration engine."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._handle = _lib().lvna_cal_create()
        if not self._handle:
            raise ControlError("calibration_error", _last_error())

    def __del__(self) -> None:
        handle = getattr(self, "_handle", None)
        if handle:
            try:
                _lib().lvna_cal_destroy(handle)
            except Exception:
                pass
            self._handle = None

    def load_file(self, path: Path | str) -> dict:
        text = Path(path).read_text(encoding="utf-8")
        return self.from_json(text)

    def save_file(self, path: Path | str, *, indent: int = 1) -> Path:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(self.to_json(indent=indent) + "\n", encoding="utf-8")
        return dest

    def from_json(self, json_str: str) -> dict:
        with self._lock:
            rc = _lib().lvna_cal_from_json(self._handle, json_str.encode("utf-8"))
            if rc != 0:
                raise ControlError("calibration_error", _last_error())
            return self.info()

    def to_json(self, *, indent: int = 1) -> str:
        with self._lock:
            return _take_c_string(_lib().lvna_cal_to_json(self._handle, indent))

    def set_calkit(self, calkit_data: dict | str) -> None:
        text = calkit_data if isinstance(calkit_data, str) else json.dumps(calkit_data)
        with self._lock:
            rc = _lib().lvna_cal_set_calkit_json(self._handle, text.encode("utf-8"))
            if rc != 0:
                raise ControlError("calibration_error", _last_error())

    def get_calkit(self) -> dict:
        with self._lock:
            return json.loads(_take_c_string(_lib().lvna_cal_get_calkit_json(self._handle, -1)))

    def set_device_serial(self, serial: str) -> None:
        with self._lock:
            _lib().lvna_cal_set_device(self._handle, serial.encode("utf-8"))

    def clear(self) -> None:
        with self._lock:
            _lib().lvna_cal_clear_measurements(self._handle)

    def set_oneport(
        self,
        meas_type: str,
        port: int,
        frequencies: np.ndarray,
        values: np.ndarray,
        *,
        standard_id: int = 0,
        timestamp: int = 0,
        append: bool = False,
    ) -> None:
        f_arr, f_ptr = _as_f64_ptr(frequencies)
        v_arr, v_ptr = _as_c128_ptr(values)
        if len(f_arr) != len(v_arr) or len(f_arr) == 0:
            raise ControlError("invalid_argument", "frequencies and values must have matching non-zero length")
        with self._lock:
            rc = _lib().lvna_cal_set_oneport(
                self._handle, meas_type.encode("utf-8"), int(port), int(standard_id), int(timestamp),
                f_ptr, v_ptr, len(f_arr), 1 if append else 0,
            )
            if rc != 0:
                raise ControlError("calibration_error", _last_error())

    def set_twoport(
        self,
        meas_type: str,
        port1: int,
        port2: int,
        frequencies: np.ndarray,
        s11: np.ndarray,
        s21: np.ndarray,
        s12: np.ndarray,
        s22: np.ndarray,
        *,
        standard_id: int = 0,
        timestamp: int = 0,
        reverse_standard: bool = False,
        append: bool = False,
    ) -> None:
        f_arr, f_ptr = _as_f64_ptr(frequencies)
        a11, p11 = _as_c128_ptr(s11)
        a21, p21 = _as_c128_ptr(s21)
        a12, p12 = _as_c128_ptr(s12)
        a22, p22 = _as_c128_ptr(s22)
        n = len(f_arr)
        if any(len(a) != n for a in (a11, a21, a12, a22)) or n == 0:
            raise ControlError("invalid_argument", "all S-parameter arrays must match frequency length")
        with self._lock:
            rc = _lib().lvna_cal_set_twoport(
                self._handle, meas_type.encode("utf-8"), int(port1), int(port2), int(standard_id),
                int(timestamp), 1 if reverse_standard else 0,
                f_ptr, p11, p21, p12, p22, n, 1 if append else 0,
            )
            if rc != 0:
                raise ControlError("calibration_error", _last_error())

    def set_isolation_2port(
        self, frequencies: np.ndarray, s21: np.ndarray, s12: np.ndarray, *, timestamp: int = 0
    ) -> None:
        f_arr, f_ptr = _as_f64_ptr(frequencies)
        a21, p21 = _as_c128_ptr(s21)
        a12, p12 = _as_c128_ptr(s12)
        n = len(f_arr)
        if len(a21) != n or len(a12) != n or n == 0:
            raise ControlError("invalid_argument", "isolation arrays must match frequency length")
        with self._lock:
            rc = _lib().lvna_cal_set_isolation_2port(self._handle, int(timestamp), f_ptr, p21, p12, n)
            if rc != 0:
                raise ControlError("calibration_error", _last_error())

    def set_solr_options(self, *, thru_delay_ps: float = 0.0, flip_phase: bool = False) -> None:
        with self._lock:
            rc = _lib().lvna_cal_set_solr_options(self._handle, float(thru_delay_ps), 1 if flip_phase else 0)
            if rc != 0:
                raise ControlError("calibration_error", _last_error())

    def compute(
        self,
        cal_type: str,
        ports: list[int] | tuple[int, ...],
        *,
        thru_delay_ps: float = 0.0,
        flip_phase: bool = False,
    ) -> dict:
        port_arr = (ctypes.c_uint * len(ports))(*[int(p) for p in ports])
        with self._lock:
            if cal_type.upper() in ("SOLR", "UNKNOWNTHROUGH", "UNKNOWN_THROUGH"):
                rc_opt = _lib().lvna_cal_set_solr_options(self._handle, float(thru_delay_ps), 1 if flip_phase else 0)
                if rc_opt != 0:
                    raise ControlError("calibration_error", _last_error())
            rc = _lib().lvna_cal_compute(self._handle, cal_type.encode("utf-8"), port_arr, len(ports))
            if rc != 0:
                raise ControlError("calibration_error", _last_error())
            return self.info()

    def info(self) -> dict:
        with self._lock:
            return json.loads(_take_c_string(_lib().lvna_cal_info_json(self._handle)))

    def error_terms(self) -> dict:
        with self._lock:
            return json.loads(_take_c_string(_lib().lvna_cal_error_terms_json(self._handle)))

    def interpolation_status(self, frequencies: np.ndarray) -> str:
        f_arr, f_ptr = _as_f64_ptr(frequencies)
        with self._lock:
            code = _lib().lvna_cal_interpolation(self._handle, f_ptr, len(f_arr))
        return _INTERP_NAMES.get(code, "none")

    def correct_2port(
        self,
        frequencies: np.ndarray,
        s11: np.ndarray,
        s21: np.ndarray,
        s12: np.ndarray,
        s22: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]:
        f_arr, f_ptr = _as_f64_ptr(frequencies)
        o11 = np.array(s11, dtype=np.complex128, copy=True, order="C")
        o21 = np.array(s21, dtype=np.complex128, copy=True, order="C")
        o12 = np.array(s12, dtype=np.complex128, copy=True, order="C")
        o22 = np.array(s22, dtype=np.complex128, copy=True, order="C")
        n = len(f_arr)
        with self._lock:
            status_code = _lib().lvna_cal_interpolation(self._handle, f_ptr, n)
            if status_code != 0:
                rc = _lib().lvna_cal_correct_2port(
                    self._handle,
                    f_ptr,
                    o11.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                    o21.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                    o12.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                    o22.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
                    n,
                )
                if rc != 0:
                    raise ControlError("calibration_error", _last_error())
        return o11, o21, o12, o22, _INTERP_NAMES.get(status_code, "none")


# -- Native De-embedding, TDR & Group Delay --------------------------------------------

def apply_port_extension_2port(
    port: int,
    delay_s: float,
    dc_loss_db: float,
    loss_db: float,
    ref_freq_hz: float,
    frequencies: np.ndarray,
    s11: np.ndarray,
    s21: np.ndarray,
    s12: np.ndarray,
    s22: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    f_arr, f_ptr = _as_f64_ptr(frequencies)
    o11 = np.array(s11, dtype=np.complex128, copy=True, order="C")
    o21 = np.array(s21, dtype=np.complex128, copy=True, order="C")
    o12 = np.array(s12, dtype=np.complex128, copy=True, order="C")
    o22 = np.array(s22, dtype=np.complex128, copy=True, order="C")
    rc = _lib().lvna_port_extension_apply_2port(
        int(port), float(delay_s), float(dc_loss_db), float(loss_db), float(ref_freq_hz),
        f_ptr,
        o11.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        o21.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        o12.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        o22.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        len(f_arr),
    )
    if rc != 0:
        raise ControlError("calibration_error", _last_error())
    return o11, o21, o12, o22


def autofit_port_extension(
    frequencies: np.ndarray, reflection: np.ndarray, standard: np.ndarray | None = None
) -> dict:
    f_arr, f_ptr = _as_f64_ptr(frequencies)
    r_arr, r_ptr = _as_c128_ptr(reflection)
    s_arr, s_ptr = _as_c128_ptr(standard)
    delay, dc, loss, fref = ctypes.c_double(), ctypes.c_double(), ctypes.c_double(), ctypes.c_double()
    rc = _lib().lvna_port_extension_autofit(
        f_ptr, r_ptr, s_ptr, len(f_arr),
        ctypes.byref(delay), ctypes.byref(dc), ctypes.byref(loss), ctypes.byref(fref),
    )
    if rc != 0:
        raise ControlError("calibration_error", _last_error())
    return {
        "delay_s": delay.value,
        "dc_loss_db": dc.value,
        "loss_db": loss.value,
        "ref_freq_hz": fref.value,
    }


def renormalize_impedance_2port(
    z0_old: float, z0_new: float, s11: np.ndarray, s21: np.ndarray, s12: np.ndarray, s22: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    o11 = np.array(s11, dtype=np.complex128, copy=True, order="C")
    o21 = np.array(s21, dtype=np.complex128, copy=True, order="C")
    o12 = np.array(s12, dtype=np.complex128, copy=True, order="C")
    o22 = np.array(s22, dtype=np.complex128, copy=True, order="C")
    rc = _lib().lvna_impedance_renorm_2port(
        float(z0_old), float(z0_new),
        o11.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        o21.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        o12.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        o22.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        len(o11),
    )
    if rc != 0:
        raise ControlError("calibration_error", _last_error())
    return o11, o21, o12, o22


def group_delay(frequencies: np.ndarray, s_values: np.ndarray, *, aperture: int = 5) -> np.ndarray:
    f_arr, f_ptr = _as_f64_ptr(frequencies)
    s_arr, s_ptr = _as_c128_ptr(s_values)
    out = np.zeros(len(f_arr), dtype=np.float64)
    rc = _lib().lvna_group_delay(f_ptr, s_ptr, len(f_arr), int(aperture),
                                 out.ctypes.data_as(ctypes.POINTER(ctypes.c_double)))
    if rc != 0:
        raise ControlError("calibration_error", _last_error())
    return out


def is_harmonic_grid(frequencies: np.ndarray, tolerance: float = 0.01) -> bool:
    f = np.asarray(frequencies, dtype=float)
    if len(f) < 2 or f[0] <= 0:
        return False
    step = f[1] - f[0]
    return bool(abs(f[0] - step) <= tolerance * step and np.allclose(np.diff(f), step, rtol=tolerance, atol=0))


def tdr(
    frequencies: np.ndarray,
    s_values: np.ndarray,
    *,
    mode: str = "auto",
    window: str = "hann",
    window_param: float = 6.0,
    velocity_factor: float = 0.66,
    max_distance_m: float | None = None,
    min_fft_size: int = 4096,
    z0: float = Z0,
) -> dict:
    f_arr, f_ptr = _as_f64_ptr(frequencies)
    s_arr, s_ptr = _as_c128_ptr(s_values)
    if mode == "auto":
        mode = "lowpass_step" if is_harmonic_grid(f_arr) else "bandpass"
    if mode not in _TDR_MODES:
        raise ControlError("invalid_argument", f"mode must be auto, {', '.join(_TDR_MODES)}")
    if window not in _TDR_WINDOWS:
        raise ControlError("invalid_argument", f"window must be one of {', '.join(_TDR_WINDOWS)}")
    if not 0.1 <= velocity_factor <= 1.0:
        raise ControlError("invalid_argument", "velocity_factor must be 0.1..1.0")

    raw = json.loads(
        _take_c_string(
            _lib().lvna_tdr_json(
                f_ptr, s_ptr, len(f_arr), _TDR_MODES[mode], _TDR_WINDOWS[window],
                float(window_param), 5, int(min_fft_size), float(velocity_factor), float(z0),
            )
        )
    )
    dist = np.asarray(raw["distance_m"], dtype=float)
    imp = np.asarray(raw["impulse_re"], dtype=float) + 1j * np.asarray(raw["impulse_im"], dtype=float)
    limit = (raw["range_m"] if mode != "bandpass" else raw["range_m"] / 2.0) if max_distance_m is None else max_distance_m
    keep = (dist >= 0.0) & (dist <= limit)
    if mode == "bandpass":
        values = db(imp[keep])
        unit, quantity = "dB", "reflection"
    elif mode == "lowpass_impulse":
        values = np.real(imp[keep])
        unit, quantity = "rho", "impulse"
    else:
        values = np.asarray(raw["impedance_ohm"], dtype=float)[keep]
        unit, quantity = "ohm", "impedance"

    d_keep = dist[keep]
    mag = np.abs(imp[keep])
    peaks = _tdr_peaks(d_keep, mag, 5)
    return {
        "mode": mode,
        "window": window,
        "velocity_factor": velocity_factor,
        "unit": unit,
        "quantity": quantity,
        "distance_m": [round(float(x), 5) for x in d_keep],
        "values": [round(float(x), 6) for x in values],
        "resolution_m": float(raw["resolution_m"]),
        "range_m": float(raw["range_m"]),
        "peaks": peaks,
    }


def _tdr_peaks(distance: np.ndarray, strength: np.ndarray, count: int) -> list[dict]:
    if len(strength) < 3:
        return []
    inner = (strength[1:-1] >= strength[:-2]) & (strength[1:-1] > strength[2:])
    idx = np.nonzero(inner)[0] + 1
    if not len(idx):
        return []
    floor = float(np.max(strength[idx])) * 0.05
    chosen = sorted(idx, key=lambda i: -strength[i])[:count]
    return [{"distance_m": round(float(distance[i]), 5), "strength": round(float(strength[i]), 6)}
            for i in sorted(chosen) if strength[i] >= floor]


# -- High-level RF conversions, 2-port summaries & comparison helpers -------------------

def as_complex(pairs) -> np.ndarray:
    arr = np.asarray(pairs, dtype=float)
    if arr.ndim != 2 or arr.shape[1] != 2:
        raise ValueError("complex values must be [re, im] pairs")
    return np.ascontiguousarray(arr[:, 0] + 1j * arr[:, 1], dtype=np.complex128)


def as_pairs(values: np.ndarray, digits: int = 7) -> list[list[float]]:
    return [[round(float(v.real), digits), round(float(v.imag), digits)] for v in values]


def db(values: np.ndarray) -> np.ndarray:
    return 20.0 * np.log10(np.maximum(np.abs(values), EPS))


def swr(gamma: np.ndarray) -> np.ndarray:
    mag = np.minimum(np.abs(gamma), 0.999999)
    return (1.0 + mag) / (1.0 - mag)


def impedance(gamma: np.ndarray, z0: float = Z0) -> np.ndarray:
    return z0 * (1.0 + gamma) / np.where(np.abs(1.0 - gamma) < EPS, EPS, 1.0 - gamma)


def interpolate_complex(frequencies: np.ndarray, values: np.ndarray, at) -> np.ndarray:
    f = np.asarray(frequencies, dtype=float)
    return np.interp(at, f, values.real) + 1j * np.interp(at, f, values.imag)


def point_values(
    frequency: float,
    s11: complex,
    s21: complex | None = None,
    s12: complex | None = None,
    s22: complex | None = None,
    z0: float = Z0,
) -> dict:
    z1 = complex(impedance(np.array([s11]), z0)[0])
    omega = 2.0 * math.pi * frequency
    reactive = {}
    if omega > 0 and abs(z1.imag) > 1e-9:
        if z1.imag > 0:
            reactive["inductance_h"] = z1.imag / omega
        else:
            reactive["capacitance_f"] = -1.0 / (omega * z1.imag)
    s11_db = float(db(np.array([s11]))[0])
    out = {
        "frequency_hz": frequency,
        "s11_db": s11_db,
        "return_loss_db": -s11_db,
        "swr": float(swr(np.array([s11]))[0]),
        "s11_phase_deg": math.degrees(math.atan2(s11.imag, s11.real)),
        "r_ohm": z1.real,
        "x_ohm": z1.imag,
        "z_abs_ohm": abs(z1),
        **reactive,
    }
    if s21 is not None:
        out["s21_db"] = float(db(np.array([s21]))[0])
        out["s21_phase_deg"] = math.degrees(math.atan2(s21.imag, s21.real))
    if s12 is not None:
        out["s12_db"] = float(db(np.array([s12]))[0])
        out["s12_phase_deg"] = math.degrees(math.atan2(s12.imag, s12.real))
    if s22 is not None:
        z2 = complex(impedance(np.array([s22]), z0)[0])
        out["s22_db"] = float(db(np.array([s22]))[0])
        out["s22_swr"] = float(swr(np.array([s22]))[0])
        out["s22_phase_deg"] = math.degrees(math.atan2(s22.imag, s22.real))
        out["s22_r_ohm"] = z2.real
        out["s22_x_ohm"] = z2.imag
    return out


def _contiguous_band(frequencies: np.ndarray, values_db: np.ndarray, center_idx: int, threshold_db: float, below: bool):
    cond = (lambda v: v <= threshold_db) if below else (lambda v: v >= threshold_db)
    if not cond(values_db[center_idx]):
        return None
    low = high = center_idx
    while low > 0 and cond(values_db[low - 1]):
        low -= 1
    while high < len(values_db) - 1 and cond(values_db[high + 1]):
        high += 1

    def crossing(inside: int, outside: int) -> float:
        if outside < 0 or outside >= len(values_db):
            return float(frequencies[inside])
        a, b = values_db[inside], values_db[outside]
        share = 0.0 if a == b else (threshold_db - a) / (b - a)
        return float(frequencies[inside] + share * (frequencies[outside] - frequencies[inside]))

    f_low, f_high = crossing(low, low - 1), crossing(high, high + 1)
    f_ref = float(frequencies[center_idx])
    return {
        "low_hz": f_low,
        "high_hz": f_high,
        "bandwidth_hz": f_high - f_low,
        "edge_low": low == 0,
        "edge_high": high == len(values_db) - 1,
        "fractional": (f_high - f_low) / f_ref if f_ref > 0 else None,
    }


def summary(
    frequencies: np.ndarray,
    s11: np.ndarray,
    s21: np.ndarray | None = None,
    s12: np.ndarray | None = None,
    s22: np.ndarray | None = None,
    *,
    threshold_db: float = -10.0,
    z0: float = Z0,
) -> dict:
    """Comprehensive 2-port VNA summary for human readouts and AI agents."""
    f = np.asarray(frequencies, dtype=float)
    s11_db = db(s11)
    best1 = int(np.argmin(s11_db))
    result = {
        "best": point_values(
            float(f[best1]),
            complex(s11[best1]),
            None if s21 is None else complex(s21[best1]),
            None if s12 is None else complex(s12[best1]),
            None if s22 is None else complex(s22[best1]),
            z0=z0,
        ),
        "threshold_db": threshold_db,
        "band": _contiguous_band(f, s11_db, best1, threshold_db, below=True),
    }
    if s22 is not None and np.any(np.abs(s22) > 0):
        s22_db = db(s22)
        best2 = int(np.argmin(s22_db))
        result["port2_best"] = {
            "frequency_hz": float(f[best2]),
            "s22_db": float(s22_db[best2]),
            "swr": float(swr(np.array([s22[best2]]))[0]),
            "band": _contiguous_band(f, s22_db, best2, threshold_db, below=True),
        }
    if s21 is not None and np.any(np.abs(s21) > 0):
        s21_db = db(s21)
        peak = int(np.argmax(s21_db))
        peak_db = float(s21_db[peak])
        result["s21"] = {
            "max_frequency_hz": float(f[peak]),
            "max_db": peak_db,
            "min_db": float(np.min(s21_db)),
            "band_3db": _contiguous_band(f, s21_db, peak, peak_db - 3.0, below=False),
            "band_6db": _contiguous_band(f, s21_db, peak, peak_db - 6.0, below=False),
        }
    if s12 is not None and np.any(np.abs(s12) > 0):
        s12_db = db(s12)
        peak12 = int(np.argmax(s12_db))
        result["s12"] = {
            "max_frequency_hz": float(f[peak12]),
            "max_db": float(s12_db[peak12]),
            "min_db": float(np.min(s12_db)),
        }
        if s21 is not None and np.any(np.abs(s21) > 0):
            diff = np.abs(s21 - s12)
            result["reciprocity_max_delta"] = float(np.max(diff))
    return result


def compare_sweeps(ref: dict, test: dict) -> dict:
    """Compare two Touchstone/sweep datasets point-by-point (for LibreVNA-GUI A/B verification)."""
    f_ref = np.asarray(ref["frequencies_hz"], dtype=float)
    f_test = np.asarray(test["frequencies_hz"], dtype=float)
    same_grid = len(f_ref) == len(f_test) and np.allclose(f_ref, f_test, rtol=0, atol=1.0)
    report: dict = {
        "ref_points": len(f_ref),
        "test_points": len(f_test),
        "same_grid": bool(same_grid),
        "start_hz": float(f_ref[0]) if len(f_ref) else None,
        "stop_hz": float(f_ref[-1]) if len(f_ref) else None,
        "parameters": {},
    }
    for param in ("s11", "s21", "s12", "s22"):
        a = ref.get(param)
        b = test.get(param)
        if a is None or b is None:
            continue
        a = np.asarray(a, dtype=np.complex128)
        b = np.asarray(b, dtype=np.complex128)
        if not same_grid:
            b = interpolate_complex(f_test, b, f_ref)
        diff = a - b
        mag_diff = np.abs(diff)
        db_diff = np.abs(db(a) - db(b))
        ph_diff = np.abs(np.degrees(np.angle(a * np.conj(b) + 1e-30)))
        worst_idx = int(np.argmax(mag_diff))
        report["parameters"][param] = {
            "max_complex_err": float(np.max(mag_diff)),
            "rms_complex_err": float(np.sqrt(np.mean(mag_diff ** 2))),
            "max_db_err": float(np.max(db_diff)),
            "rms_db_err": float(np.sqrt(np.mean(db_diff ** 2))),
            "max_phase_deg_err": float(np.max(ph_diff)),
            "worst_freq_hz": float(f_ref[worst_idx]),
        }
    return report
