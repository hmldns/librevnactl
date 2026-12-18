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
from .errors import ControlError
from .librecal import LibreCAL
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

    def __init__(
        self,
        *,
        location=None,
        serial="DEMO00000001",
        timeout=2.0,
        trace=None,
        noise_std=3e-4,
        librecal_state: "DemoLibreCALState | None" = None,
    ):
        self.location = location or "demo"
        self.serial = serial or "DEMO00000001"
        self.timeout = timeout
        self.cancel = threading.Event()
        self.noise_std = noise_std
        self.fixture = "dut"  # can be switched to open/short/load/thru/isolation during demo cal
        self.librecal_state = librecal_state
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
        if self.librecal_state is not None and self.librecal_state.has_active_switch():
            s11, s21, s12, s22 = self.librecal_state.evaluate_vna_ports(freqs)
        else:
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


# -- Synthetic LibreCAL (Full SCPI + Non-Ideal Factory Touchstone Model) ----------------

def _librecal_std_1p(f_hz: np.ndarray, port: int, kind: str) -> np.ndarray:
    """Non-ideal per-port LibreCAL standard S11 (distinct delay/loss per port to exercise Touchstone cal)."""
    delay_s = (115e-12 + 12e-12 * port)
    loss_neper = (0.04 + 0.008 * port) * np.sqrt(np.maximum(f_hz, 0.0) / 1e9)
    prop = np.exp(-2.0 * (loss_neper + 1j * 2.0 * np.pi * f_hz * delay_s))
    if kind == "OPEN":
        # Mild capacitive fringing phase roll-off
        c_f = (35e-15 + 3e-15 * port)
        w = 2.0 * np.pi * f_hz
        z_open = np.where(w > 0, -1j / np.maximum(w * c_f, 1e-30), 1e12 + 0j)
        gamma = np.where(w > 0, (z_open - 50.0) / (z_open + 50.0), 1.0 + 0j)
        return gamma * prop
    if kind == "SHORT":
        l_s = (25e-12 + 2e-12 * port)
        z_short = 1j * 2.0 * np.pi * f_hz * l_s
        gamma = (z_short - 50.0) / (z_short + 50.0)
        return gamma * prop
    # LOAD: realistic ~-30 dB return loss with slight frequency tilt
    return (0.015 + 0.004 * port + 0.012 * (f_hz / 6e9)) * np.exp(-1j * (2.0 * np.pi * f_hz * delay_s + 0.3 * port))


def _librecal_thru_2p(f_hz: np.ndarray, p_lo: int, p_hi: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Non-ideal asymmetric 2-port LibreCAL THROUGH (S11, S21, S12, S22) with ~498 ps delay."""
    delay_s = 498e-12 + 8e-12 * (p_lo + p_hi - 3)
    atten = np.exp(-(0.06 + 0.05 * np.sqrt(np.maximum(f_hz, 0.0) / 1e9)))
    s21 = atten * np.exp(-1j * 2.0 * np.pi * f_hz * delay_s)
    s12 = s21 * (0.998 * np.exp(1j * 0.005))
    # Intentionally asymmetric S11 vs S22 to verify reverseStandard handling!
    s11 = (0.025 + 0.015 * (f_hz / 6e9)) * np.exp(-1j * (2.0 * np.pi * f_hz * 140e-12 + 0.2 * p_lo))
    s22 = (0.045 + 0.018 * (f_hz / 6e9)) * np.exp(-1j * (2.0 * np.pi * f_hz * 190e-12 - 0.3 * p_hi))
    return s11, s21, s12, s22


class DemoLibreCALState:
    """Shared synthetic LibreCAL module state coupled to DemoLibreVNA."""

    def __init__(
        self,
        *,
        serial: str = "DEMOCAL0001",
        firmware: str = "0.2.3",
        num_ports: int = 4,
        temperature_c: float = 35.0,
        stabilized: bool = True,
        heater_power_w: float = 0.42,
        port_wiring: dict[int, int] | None = None,
        coeff_points: int = 121,
    ):
        self.serial = serial
        self.firmware = firmware
        self.num_ports = num_ports
        self.temperature_c = temperature_c
        self.stabilized = stabilized
        self.heater_power_w = heater_power_w
        # Maps VNA port (1, 2) -> LibreCAL port (1..4)
        self.port_wiring: dict[int, int] = dict(port_wiring if port_wiring is not None else {1: 1, 2: 2})
        self.ports: dict[int, str] = {p: "NONE" for p in range(1, num_ports + 1)}
        self.coeff_freqs_hz = np.linspace(100_000.0, 6_000_000_000.0, coeff_points)

    def has_active_switch(self) -> bool:
        return any(state != "NONE" for state in self.ports.values())

    def reset_ports(self) -> None:
        for p in range(1, self.num_ports + 1):
            self.ports[p] = "NONE"

    def set_port(self, port: int, std: str, dest: int | None = None) -> None:
        if std == "THROUGH":
            assert dest is not None
            # Disconnect any prior through links on either port
            for p, st in list(self.ports.items()):
                if st == f"THROUGH {port}" or st == f"THROUGH {dest}":
                    self.ports[p] = "NONE"
            self.ports[port] = f"THROUGH {dest}"
            self.ports[dest] = f"THROUGH {port}"
        else:
            prev = self.ports.get(port, "NONE")
            if prev.startswith("THROUGH "):
                other = int(prev.split()[1])
                self.ports[other] = "NONE"
            self.ports[port] = std

    def evaluate_vna_ports(self, freqs: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        n = len(freqs)
        z = np.zeros(n, dtype=np.complex128)
        p1_cal = self.port_wiring.get(1)
        p2_cal = self.port_wiring.get(2)
        st1 = self.ports.get(p1_cal, "NONE") if p1_cal else "NONE"
        st2 = self.ports.get(p2_cal, "NONE") if p2_cal else "NONE"

        if p1_cal and p2_cal and st1 == f"THROUGH {p2_cal}":
            lo, hi = min(p1_cal, p2_cal), max(p1_cal, p2_cal)
            t11, t21, t12, t22 = _librecal_thru_2p(freqs, lo, hi)
            if p1_cal < p2_cal:
                return t11, t21, t12, t22
            return t22, t12, t21, t11

        def _refl(cal_p: int | None, st: str) -> np.ndarray:
            if cal_p is None or st == "NONE":
                return np.ones(n, dtype=np.complex128) * 0.92
            if st in ("OPEN", "SHORT", "LOAD"):
                return _librecal_std_1p(freqs, cal_p, st)
            return np.zeros(n, dtype=np.complex128)

        return _refl(p1_cal, st1), z.copy(), z.copy(), _refl(p2_cal, st2)

    def format_touchstone_lines(self, param: str) -> list[str]:
        f_ghz = self.coeff_freqs_hz / 1e9
        if param.endswith("_THROUGH"):
            digits = param.removeprefix("P").removesuffix("_THROUGH")
            p_lo, p_hi = int(digits[0]), int(digits[1])
            s11, s21, s12, s22 = _librecal_thru_2p(self.coeff_freqs_hz, p_lo, p_hi)
            lines = ["! Synthetic Demo LibreCAL factory coefficient", "# GHz S RI R 50.0"]
            for i in range(len(f_ghz)):
                lines.append(
                    f"{f_ghz[i]:.9f} {s11[i].real:.8f} {s11[i].imag:.8f} "
                    f"{s21[i].real:.8f} {s21[i].imag:.8f} "
                    f"{s12[i].real:.8f} {s12[i].imag:.8f} "
                    f"{s22[i].real:.8f} {s22[i].imag:.8f}"
                )
            return lines
        p_str, kind = param.split("_", 1)
        port = int(p_str.removeprefix("P"))
        s11 = _librecal_std_1p(self.coeff_freqs_hz, port, kind)
        lines = ["! Synthetic Demo LibreCAL factory coefficient", "# GHz S RI R 50.0"]
        for i in range(len(f_ghz)):
            lines.append(f"{f_ghz[i]:.9f} {s11[i].real:.8f} {s11[i].imag:.8f}")
        return lines

    def format_point_csv(self, param: str, idx: int) -> str:
        f_ghz = self.coeff_freqs_hz[idx] / 1e9
        if param.endswith("_THROUGH"):
            digits = param.removeprefix("P").removesuffix("_THROUGH")
            p_lo, p_hi = int(digits[0]), int(digits[1])
            s11, s21, s12, s22 = _librecal_thru_2p(self.coeff_freqs_hz[idx : idx + 1], p_lo, p_hi)
            return (
                f"{f_ghz:.9f},{s11[0].real:.8f},{s11[0].imag:.8f},"
                f"{s21[0].real:.8f},{s21[0].imag:.8f},"
                f"{s12[0].real:.8f},{s12[0].imag:.8f},"
                f"{s22[0].real:.8f},{s22[0].imag:.8f}"
            )
        p_str, kind = param.split("_", 1)
        port = int(p_str.removeprefix("P"))
        s11 = _librecal_std_1p(self.coeff_freqs_hz[idx : idx + 1], port, kind)
        return f"{f_ghz:.9f},{s11[0].real:.8f},{s11[0].imag:.8f}"


class DemoLibreCALTransport:
    """In-memory SCPI transport exercising the real `LibreCAL` driver against `DemoLibreCALState`."""

    name = "demo_scpi"

    def __init__(self, state: DemoLibreCALState):
        self.state = state
        self._open = False
        self._rx_lines: list[str] = []

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self._open = True
        self._rx_lines.clear()

    def close(self) -> None:
        self._open = False
        self._rx_lines.clear()

    def flush(self) -> None:
        self._rx_lines.clear()

    def send_line(self, line: str, timeout: float = 2.0) -> None:
        if not self._open:
            raise ControlError("disconnected", "demo LibreCAL transport is closed")
        parts = line.strip().split()
        if not parts:
            self._rx_lines.append("ERROR")
            return
        head = parts[0].lstrip(":").upper()
        st = self.state
        if head == "*IDN?":
            self._rx_lines.append(f"LibreCAL,LibreCAL,{st.serial},{st.firmware}")
        elif head == "FIRMWARE?":
            self._rx_lines.append(st.firmware)
        elif head == "PORTS?":
            self._rx_lines.append(str(st.num_ports))
        elif head in ("TEMP?", "TEMPERATURE?"):
            self._rx_lines.append(f"{st.temperature_c:.3f}")
        elif head in ("TEMP:STABLE?", "TEMPERATURE:STABLE?"):
            self._rx_lines.append("TRUE" if st.stabilized else "FALSE")
        elif head in ("HEAT:POW?", "HEATER:POWER?"):
            self._rx_lines.append(f"{st.heater_power_w:.3f}")
        elif head in ("COEFF:LIST?", "COEFFICIENT:LIST?"):
            self._rx_lines.append("FACTORY")
        elif head == "PORT?" and len(parts) == 2:
            p = int(parts[1])
            self._rx_lines.append(st.ports.get(p, "ERROR"))
        elif head == "PORT" and len(parts) >= 3:
            p = int(parts[1])
            std = parts[2].upper()
            dest = int(parts[3]) if std == "THROUGH" and len(parts) >= 4 else None
            if not (1 <= p <= st.num_ports) or (std == "THROUGH" and (dest is None or dest == p or not 1 <= dest <= st.num_ports)):
                self._rx_lines.append("ERROR")
            else:
                st.set_port(p, std, dest)
                self._rx_lines.append("")
        elif head in ("COEFF:NUM?", "COEFFICIENT:NUM?") and len(parts) == 3:
            if parts[1] != "FACTORY":
                self._rx_lines.append("0")
            else:
                self._rx_lines.append(str(len(st.coeff_freqs_hz)))
        elif head in ("COEFF:GET?", "COEFFICIENT:GET?") and len(parts) == 3:
            if parts[1] != "FACTORY":
                self._rx_lines.append("ERROR")
            else:
                self._rx_lines.append("START")
                self._rx_lines.extend(st.format_touchstone_lines(parts[2]))
                self._rx_lines.append("END")
        elif head in ("COEFF:GET?", "COEFFICIENT:GET?") and len(parts) == 4:
            idx = int(parts[3])
            if parts[1] != "FACTORY" or not (0 <= idx < len(st.coeff_freqs_hz)):
                self._rx_lines.append("ERROR")
            else:
                self._rx_lines.append(st.format_point_csv(parts[2], idx))
        else:
            self._rx_lines.append("ERROR")

    def read_line(self, timeout: float = 2.0) -> str:
        if not self._rx_lines:
            raise ControlError("timeout", "demo LibreCAL transport has no queued response")
        return self._rx_lines.pop(0)


def make_demo_pair(
    *,
    port_wiring: dict[int, int] | None = None,
    noise_std: float = 3e-4,
    stabilized: bool = True,
    firmware: str = "0.2.3",
):
    """Create coupled `(vna_factory, librecal_factory, librecal_list_fn, cal_state)` for `--demo` and tests."""
    cal_state = DemoLibreCALState(port_wiring=port_wiring, stabilized=stabilized, firmware=firmware)

    def vna_factory(**kwargs):
        return DemoLibreVNA(noise_std=noise_std, librecal_state=cal_state, **kwargs)

    def librecal_factory(serial=None, location=None, timeout=2.0):
        if serial and serial != cal_state.serial:
            raise ControlError("not_found", f"Demo LibreCAL {serial!r} not found")
        dev = LibreCAL(serial=cal_state.serial, location="demo-cal", timeout=timeout, transport=DemoLibreCALTransport(cal_state))
        dev.settle_seconds = 0.0
        return dev

    def librecal_list_fn():
        return [{
            "location": "demo-cal",
            "vid": 0x1209,
            "pid": 0x4122,
            "vid_pid": "1209:4122",
            "manufacturer": "LibreVNA",
            "product": "LibreCAL",
            "serial": cal_state.serial,
            "tty": None,
            "tty_accessible": True,
            "devnode": None,
            "usb_accessible": True,
            "vendor_driver": None,
            "accessible": True,
            "demo": True,
        }]

    return vna_factory, librecal_factory, librecal_list_fn, cal_state
