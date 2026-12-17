"""Synthetic 2-port LibreVNA device for `--demo` mode and realistic calibration testing.

Applies a realistic 12-term RF fixture error box to a simulated 2-port DUT (or synthetic
calibration standards: open, short, load, thru, isolation), so running SOLT/OSL calibration
in `--demo` mode visibly removes the error box and recovers the true DUT response.
"""
from __future__ import annotations

import threading
import time
import numpy as np

from .driver import RawProgress, RawSweep
from .protocol import DeviceInfo, DeviceStatus, PROTOCOL_VERSION, ReferenceSettings, SweepSettings


def _error_box(f: np.ndarray):
    x = f / 6e9
    e00 = (0.04 + 0.02 * x) * np.exp(1j * (-1.8 * x + 0.3))
    e11 = (0.07 + 0.03 * x) * np.exp(1j * (1.2 * x - 0.5))
    e10e01 = (0.86 - 0.14 * x) * np.exp(-1j * (4.2 * x + 0.2))
    e22 = (0.06 + 0.02 * x) * np.exp(1j * (-0.9 * x + 0.4))
    e10e32 = (0.78 - 0.16 * x) * np.exp(-1j * (5.5 * x + 0.1))
    e30 = 0.0005 * np.exp(1j * (2.3 * x))

    e33 = (0.035 + 0.025 * x) * np.exp(1j * (1.5 * x - 0.2))
    e22p = (0.08 + 0.02 * x) * np.exp(1j * (-1.1 * x + 0.6))
    e23e32 = (0.84 - 0.12 * x) * np.exp(-1j * (4.0 * x - 0.1))
    e11p = (0.055 + 0.02 * x) * np.exp(1j * (0.7 * x))
    e23e01 = (0.76 - 0.15 * x) * np.exp(-1j * (5.3 * x - 0.2))
    e03 = 0.0006 * np.exp(-1j * (1.9 * x))
    return e00, e11, e10e01, e22, e10e32, e30, e33, e22p, e23e32, e11p, e23e01, e03


def _apply_error_box(f: np.ndarray, s11: np.ndarray, s21: np.ndarray, s12: np.ndarray, s22: np.ndarray):
    e00, e11, e10e01, e22, e10e32, e30, e33, e22p, e23e32, e11p, e23e01, e03 = _error_box(f)
    delta = s11 * s22 - s12 * s21
    d_fwd = 1.0 - e11 * s11 - e22 * s22 + e11 * e22 * delta
    m11 = e00 + e10e01 * (s11 - e22 * delta) / d_fwd
    m21 = e30 + e10e32 * s21 / d_fwd
    d_rev = 1.0 - e11p * s11 - e22p * s22 + e11p * e22p * delta
    m22 = e33 + e23e32 * (s22 - e11p * delta) / d_rev
    m12 = e03 + e23e01 * s12 / d_rev
    return m11, m21, m12, m22


def _synthetic_dut(f: np.ndarray, fixture: str = "dut"):
    """True S-parameters for the simulated DUT or connected calibration standard."""
    n = len(f)
    if fixture == "open":
        return np.ones(n, dtype=np.complex128), np.zeros(n, dtype=np.complex128), np.zeros(n, dtype=np.complex128), np.ones(n, dtype=np.complex128)
    if fixture == "short":
        return -np.ones(n, dtype=np.complex128), np.zeros(n, dtype=np.complex128), np.zeros(n, dtype=np.complex128), -np.ones(n, dtype=np.complex128)
    if fixture in ("load", "isolation"):
        z = np.zeros(n, dtype=np.complex128)
        return z, z.copy(), z.copy(), z.copy()
    if fixture == "thru":
        z = np.zeros(n, dtype=np.complex128)
        o = np.ones(n, dtype=np.complex128)
        return z, o, o.copy(), z.copy()

    # Realistic 5.8 GHz 2-port bandpass filter + 2.45 GHz secondary resonance + coaxial delay
    f0 = 5.80e9
    bw = 260e6
    u = (f - f0) / (bw / 2.0)
    # 3-pole Chebyshev-like transmission + matched reflection dip at 5.8 GHz
    s21_band = 0.89 / (1.0 + 0.15 * u**2 + 0.08 * u**4) ** 0.5 * np.exp(-1j * (2 * np.pi * f * 1.15e-9 + 0.4 * np.arctan(u)))
    # Also a gentle 2.45 GHz pass/dip so both antenna-5g8 and antenna-2g4 look great
    u2 = (f - 2.45e9) / 110e6
    dip_5g8 = 1.0 - 0.96 / (1.0 + 0.9 * u**2 + 0.12 * u**4)
    dip_2g4 = 1.0 - 0.92 / (1.0 + 1.1 * u2**2)
    # Coaxial line reflection at 0.85m (vf=0.66) for TDR demos
    tau_cable = 2.0 * 0.85 / (299_792_458.0 * 0.66)
    refl_mag = np.clip(0.85 * dip_5g8 * dip_2g4 + 0.02, 0.015, 0.95)
    s11 = refl_mag * np.exp(-1j * (2 * np.pi * f * tau_cable + 0.35 * np.arctan(u)))
    s22 = np.clip(0.82 * dip_5g8 * dip_2g4 + 0.03, 0.02, 0.94) * np.exp(-1j * (2 * np.pi * f * (tau_cable * 0.92) - 0.2))
    s21 = s21_band + 0.45 / (1.0 + u2**2) * np.exp(-1j * 2 * np.pi * f * 0.9e-9)
    s21 = np.where(np.abs(s21) > 0.96, s21 * (0.96 / np.abs(s21)), s21)
    s12 = s21 * 0.995 * np.exp(1j * 0.02)
    return s11, s21, s12, s22


class DemoLibreVNA:
    """Drop-in replacement for LibreVNA in `--demo` mode."""

    def __init__(self, *, location=None, serial="DEMO00000001", timeout=2.0, trace=None, noise_std=3e-4):
        self.location = location or "demo"
        self.serial = serial or "DEMO00000001"
        self.timeout = timeout
        self.cancel = threading.Event()
        self.noise_std = noise_std
        self.fixture = "dut"  # can be switched to open/short/load/thru/isolation during demo cal
        self._rng = np.random.default_rng(42)
        self._settings: SweepSettings | None = None
        self._ref = ReferenceSettings()
        self.device_info = DeviceInfo(
            protocol_version=PROTOCOL_VERSION,
            fw_major=1, fw_minor=6, fw_patch=5,
            hardware_version=1, hw_revision="B",
            limits_min_freq=0, limits_max_freq=6_000_000_000,
            limits_min_ifbw=6, limits_max_ifbw=50_000,
            limits_max_points=4501,
            limits_cdbm_min=-4000, limits_cdbm_max=0,
            limits_min_rbw=13, limits_max_rbw=111_500,
            limits_max_amplitude_points=64,
            limits_max_freq_harmonic=18_000_000_000,
            num_ports=2, limits_max_dwell_time=10_239,
        )
        self.firmware = self.device_info.firmware
        self.details = {**self.device_info.as_dict(), "serial": self.serial, "location": "demo", "demo": True}
        self.device_status = DeviceStatus(
            ext_ref_available=False, ext_ref_in_use=False, fpga_configured=True,
            source_locked=True, lo1_locked=True, adc_overload=False, unlevel=False,
            temp_source_c=42, temp_lo1_c=41, temp_mcu_c=38,
        )

    def open(self) -> None:
        self.cancel.clear()

    def close(self) -> None:
        pass

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *args):
        self.close()

    def info(self) -> dict:
        return dict(self.details)

    def status(self) -> dict:
        return self.device_status.as_dict()

    def set_idle(self) -> None:
        self._settings = None

    def set_reference(self, ref: ReferenceSettings) -> None:
        self._ref = ref

    def configure_sweep(self, settings: SweepSettings) -> None:
        self._settings = settings

    def sweep_once(self, settings: SweepSettings, *, timeout=None, on_progress=None, abort_check=None) -> RawSweep | None:
        self._settings = settings
        return self._generate(settings, on_progress=on_progress, abort_check=abort_check)

    def read_sweep(self, *, timeout=None, on_progress=None, abort_check=None) -> RawSweep | None:
        assert self._settings is not None
        return self._generate(self._settings, on_progress=on_progress, abort_check=abort_check)

    def _generate(self, settings: SweepSettings, *, on_progress=None, abort_check=None) -> RawSweep | None:
        t0 = time.monotonic()
        if settings.log_sweep:
            freqs = np.geomspace(max(1, settings.f_start), settings.f_stop, settings.points)
        else:
            freqs = np.linspace(settings.f_start, settings.f_stop, settings.points)
        s11, s21, s12, s22 = _synthetic_dut(freqs, self.fixture)
        m11, m21, m12, m22 = _apply_error_box(freqs, s11, s21, s12, s22)
        if self.noise_std > 0:
            scale = self.noise_std * np.sqrt(settings.if_bandwidth / 1000.0)

            def _noise():
                return self._rng.normal(0, scale, len(freqs)) + 1j * self._rng.normal(0, scale, len(freqs))

            m11, m21, m12, m22 = m11 + _noise(), m21 + _noise(), m12 + _noise(), m22 + _noise()
        if 1 not in settings.excited_ports:
            m11 = np.zeros_like(m11)
            m21 = np.zeros_like(m21)
        if 2 not in settings.excited_ports:
            m12 = np.zeros_like(m12)
            m22 = np.zeros_like(m22)

        freqs = np.ascontiguousarray(freqs, dtype=np.float64)
        m11 = np.ascontiguousarray(m11, dtype=np.complex128)
        m21 = np.ascontiguousarray(m21, dtype=np.complex128)
        m12 = np.ascontiguousarray(m12, dtype=np.complex128)
        m22 = np.ascontiguousarray(m22, dtype=np.complex128)

        n = len(freqs)
        if on_progress is not None and n >= 8:
            # Smooth progressive scanning in --demo mode, faster for short sweeps / tests
            total_delay = min(0.8, max(0.14, n / max(800, settings.if_bandwidth) * 0.45))
            chunks = min(12, max(4, n // 10))
            step = max(1, n // chunks)
            per_chunk = total_delay / chunks
            pos = 0
            while pos < n:
                if self.cancel.is_set() or (abort_check is not None and abort_check()):
                    return None
                self.cancel.wait(per_chunk)
                if self.cancel.is_set() or (abort_check is not None and abort_check()):
                    return None
                end = min(n, pos + step)
                if end < n:
                    on_progress(RawProgress(
                        offset=pos,
                        total_points=n,
                        start_hz=float(settings.f_start),
                        stop_hz=float(settings.f_stop),
                        frequencies_hz=freqs[pos:end],
                        s11=m11[pos:end],
                        s21=m21[pos:end],
                        s12=m12[pos:end],
                        s22=m22[pos:end],
                        power_dbm=settings.power_dbm,
                        excited_ports=settings.excited_ports,
                        log_sweep=settings.log_sweep,
                    ))
                pos = end
        else:
            delay = min(0.25, max(0.04, n / max(1000, settings.if_bandwidth) * 0.15))
            self.cancel.wait(delay)

        return RawSweep(
            frequencies_hz=freqs,
            s11=m11,
            s21=m21,
            s12=m12,
            s22=m22,
            duration_s=time.monotonic() - t0,
            power_dbm=settings.power_dbm,
            excited_ports=settings.excited_ports,
        )
