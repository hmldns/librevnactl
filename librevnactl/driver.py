"""LibreVNA VNA-mode driver: stop-and-wait commands, continuous/standby sweeps, segmentation."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import queue
import threading
import time
from typing import Callable

import numpy as np

from .errors import ControlError, control_error
from .protocol import (
    DEFAULT_MAX_POINTS,
    PROTOCOL_VERSION,
    DeviceInfo,
    DeviceStatus,
    PacketDecoder,
    PacketType,
    ReferenceSettings,
    SweepSettings,
    VNADatapoint,
    encode_packet,
    unpack_device_info,
    unpack_device_status,
    unpack_vna_datapoint,
)
from .usb import USBTransport, list_devices


@dataclass
class RawSweep:
    frequencies_hz: np.ndarray  # float64 (N,)
    s11: np.ndarray             # complex128 (N,)
    s21: np.ndarray             # complex128 (N,)
    s12: np.ndarray             # complex128 (N,)
    s22: np.ndarray             # complex128 (N,)
    duration_s: float
    power_dbm: float
    excited_ports: tuple[int, ...]


@dataclass
class RawProgress:
    """Contiguous slice of newly measured points from an in-flight sweep."""
    offset: int
    total_points: int
    start_hz: float
    stop_hz: float
    frequencies_hz: np.ndarray  # float64 (K,)
    s11: np.ndarray             # complex128 (K,)
    s21: np.ndarray             # complex128 (K,)
    s12: np.ndarray             # complex128 (K,)
    s22: np.ndarray             # complex128 (K,)
    power_dbm: float
    excited_ports: tuple[int, ...]
    log_sweep: bool = False


def ports() -> list[dict]:
    """List connected LibreVNA devices (compatible with sibling tools' `ports()` helper)."""
    return list_devices()


class LibreVNA:
    """Thread-safe VNA-mode protocol driver over USBTransport (or a fake transport in tests)."""

    def __init__(
        self,
        *,
        location: str | None = None,
        serial: str | None = None,
        timeout: float = 2.0,
        transport_factory: Callable[..., USBTransport] | None = None,
        trace: Callable[[str, bytes], None] | None = None,
    ):
        self.location = location
        self.serial = serial
        self.timeout = timeout
        self._transport_factory = transport_factory or USBTransport
        self._trace = trace

        self.cancel = threading.Event()
        self._transport = None
        self._reader_thread: threading.Thread | None = None
        self._stop_reader = threading.Event()
        self._reader_error: ControlError | None = None

        self._cmd_lock = threading.Lock()
        self._ack_event = threading.Event()
        self._ack_result: str | None = None  # "ack" | "nack"
        self._info_event = threading.Event()
        self._status_event = threading.Event()

        self.device_info: DeviceInfo | None = None
        self.device_status: DeviceStatus | None = None
        self.firmware: str = ""
        self.details: dict = {}
        self.recent_logs: deque[str] = deque(maxlen=100)

        # Active sweep assembly state (touched under _sweep_lock)
        self._sweep_lock = threading.Lock()
        self._discard_datapoints = True
        self._aborted_in_flight = False
        self._active_settings: SweepSettings | None = None
        self._port_stage_map: dict[int, int] = {1: 0, 2: 1}
        self._sweep_start_t = 0.0
        self._buf_gen = 0
        self._buf_n = 0
        self._buf_seen = 0
        self._buf_last_idx = -1
        self._buf_freq: np.ndarray | None = None
        self._buf_s11: np.ndarray | None = None
        self._buf_s21: np.ndarray | None = None
        self._buf_s12: np.ndarray | None = None
        self._buf_s22: np.ndarray | None = None
        self._completed: queue.Queue[RawSweep] = queue.Queue(maxsize=4)
        self._incomplete_event = threading.Event()

    def open(self) -> None:
        self.cancel.clear()
        self._stop_reader.clear()
        self._reader_error = None
        self._transport = self._transport_factory(location=self.location, serial=self.serial)
        self._transport.open()
        try:
            self._reader_thread = threading.Thread(target=self._reader_loop, name="librevna-usb-rx", daemon=True)
            self._reader_thread.start()
            # Give reader a moment, then request DeviceInfo + DeviceStatus
            info = self.request_device_info()
            if info.protocol_version != PROTOCOL_VERSION:
                raise ControlError(
                    "protocol",
                    f"unsupported LibreVNA protocol version {info.protocol_version} (expected {PROTOCOL_VERSION})",
                )
            self.firmware = info.firmware
            self.details = {
                **info.as_dict(),
                "serial": self._transport.actual_serial or self.serial or "",
                "location": self._transport.actual_location or self.location or "",
                "vid": self._transport.vid,
                "pid": self._transport.pid,
            }
            try:
                self.request_device_status()
            except ControlError:
                pass
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._transport is not None and self._transport.is_open and self._reader_error is None:
            try:
                self.set_idle(timeout=0.4)
            except Exception:
                pass
        self._stop_reader.set()
        if self._reader_thread is not None and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=1.0)
        self._reader_thread = None
        if self._transport is not None:
            try:
                self._transport.close()
            finally:
                self._transport = None

    def __enter__(self) -> "LibreVNA":
        self.open()
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def info(self) -> dict:
        if not self.details:
            self.request_device_info()
        return dict(self.details)

    def status(self) -> dict:
        st = self.request_device_status()
        return st.as_dict()

    # -- low-level stop-and-wait command channel ----------------------------------------

    def _check_alive(self) -> None:
        if self.cancel.is_set():
            raise ControlError("stopped", "operation cancelled")
        if self._reader_error is not None:
            raise self._reader_error
        if self._transport is None or not self._transport.is_open:
            raise ControlError("disconnected", "LibreVNA is not connected")

    def _send_command(self, pkt_type: PacketType, payload: bytes = b"", *, timeout: float | None = None) -> None:
        wait_s = self.timeout if timeout is None else timeout
        packet = encode_packet(pkt_type, payload)
        with self._cmd_lock:
            self._check_alive()
            self._ack_result = None
            self._ack_event.clear()
            if self._trace:
                self._trace("tx", packet)
            self._transport.write(packet, timeout_ms=max(200, int(wait_s * 1000)))
            deadline = time.monotonic() + wait_s
            while not self._ack_event.is_set():
                if self.cancel.is_set():
                    raise ControlError("stopped", "command cancelled")
                if self._reader_error is not None:
                    raise self._reader_error
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise ControlError("timeout", f"timed out waiting for Ack to {pkt_type.name}")
                self._ack_event.wait(min(0.05, rem))
            if self._ack_result == "nack":
                raise ControlError("device_error", f"LibreVNA rejected {pkt_type.name} (Nack)")

    def request_device_info(self) -> DeviceInfo:
        self._info_event.clear()
        self._send_command(PacketType.REQUEST_DEVICE_INFO)
        if not self._info_event.wait(self.timeout):
            raise ControlError("timeout", "timed out waiting for DeviceInfo")
        assert self.device_info is not None
        return self.device_info

    def request_device_status(self) -> DeviceStatus:
        self._status_event.clear()
        self._send_command(PacketType.REQUEST_DEVICE_STATUS)
        if not self._status_event.wait(self.timeout):
            raise ControlError("timeout", "timed out waiting for DeviceStatus")
        assert self.device_status is not None
        return self.device_status

    def set_idle(self, *, timeout: float | None = None) -> None:
        with self._sweep_lock:
            self._discard_datapoints = True
            self._aborted_in_flight = False
            self._active_settings = None
        self._incomplete_event.clear()
        self._drain_completed()
        self._send_command(PacketType.SET_IDLE, timeout=timeout)

    def set_reference(self, ref: ReferenceSettings) -> None:
        """Apply external reference settings cleanly (LibreVNA requires Idle first)."""
        prev = self._active_settings
        self.set_idle()
        self._send_command(PacketType.REFERENCE, ref.pack())
        if prev is not None:
            self.configure_sweep(prev)

    def _reset_sweep_buffer(self, settings: SweepSettings) -> None:
        n = settings.points
        self._port_stage_map = settings.port_stage_map()
        self._buf_gen += 1
        self._buf_n = n
        self._buf_seen = 0
        self._buf_last_idx = -1
        self._buf_freq = np.zeros(n, dtype=np.float64)
        self._buf_s11 = np.zeros(n, dtype=np.complex128)
        self._buf_s21 = np.zeros(n, dtype=np.complex128)
        self._buf_s12 = np.zeros(n, dtype=np.complex128)
        self._buf_s22 = np.zeros(n, dtype=np.complex128)
        self._sweep_start_t = time.monotonic()

    def _drain_completed(self) -> None:
        while True:
            try:
                self._completed.get_nowait()
            except queue.Empty:
                break

    def configure_sweep(self, settings: SweepSettings) -> None:
        """Upload SweepSettings to FPGA; discards any stale datapoints until Ack."""
        with self._sweep_lock:
            self._discard_datapoints = True
            self._aborted_in_flight = False
            self._reset_sweep_buffer(settings)
        self._incomplete_event.clear()
        self._drain_completed()
        # FPGA upload for 4501 points can take slightly longer than 500 ms
        self._send_command(PacketType.SWEEP_SETTINGS, settings.pack(), timeout=max(self.timeout, 3.0))
        with self._sweep_lock:
            self._active_settings = settings
            self._sweep_start_t = time.monotonic()
            self._discard_datapoints = False

    def initiate_sweep(self) -> None:
        """Trigger one sweep while configured with standby=True."""
        with self._sweep_lock:
            if self._active_settings is None or not self._active_settings.standby:
                raise ControlError("invalid_argument", "initiate_sweep requires standby=True sweep settings")
            self._reset_sweep_buffer(self._active_settings)
            self._discard_datapoints = False
        self._incomplete_event.clear()
        self._drain_completed()
        self._send_command(PacketType.INITIATE_SWEEP)

    def read_sweep(
        self,
        *,
        timeout: float | None = None,
        on_progress: Callable[[RawProgress], None] | None = None,
        abort_check: Callable[[], bool] | None = None,
        progress_interval_s: float = 0.055,
    ) -> RawSweep | None:
        """Wait for the next completed hardware sweep, optionally emitting progressive point chunks."""
        wait_s = timeout if timeout is not None else self._estimate_sweep_timeout(self._active_settings)
        deadline = time.monotonic() + wait_s
        last_emitted = -1
        last_emit_t = 0.0
        incomplete_retries = 0
        with self._sweep_lock:
            start_gen = self._buf_gen
        while True:
            self._check_alive()
            if abort_check is not None and abort_check():
                with self._sweep_lock:
                    self._discard_datapoints = True
                    self._aborted_in_flight = True
                self._incomplete_event.clear()
                self._drain_completed()
                return None
            if self._incomplete_event.is_set():
                self._incomplete_event.clear()
                if self._active_settings is not None and self._active_settings.standby and incomplete_retries < 2:
                    incomplete_retries += 1
                    self.initiate_sweep()
                    last_emitted = -1
                    with self._sweep_lock:
                        start_gen = self._buf_gen
                    continue
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise ControlError("timeout", f"sweep timed out after {wait_s:.1f}s")
            try:
                return self._completed.get(timeout=min(0.03, rem))
            except queue.Empty:
                if on_progress is not None:
                    now = time.monotonic()
                    if now - last_emit_t >= progress_interval_s:
                        chunk = self._snapshot_progress(start_gen, last_emitted)
                        if chunk is not None:
                            last_emitted = chunk.offset + len(chunk.frequencies_hz) - 1
                            last_emit_t = now
                            on_progress(chunk)
                continue

    def _snapshot_progress(self, expected_gen: int, last_emitted: int) -> RawProgress | None:
        with self._sweep_lock:
            if (
                self._buf_gen != expected_gen
                or self._active_settings is None
                or self._buf_freq is None
                or self._buf_last_idx <= last_emitted
                or self._buf_seen <= last_emitted + 1
            ):
                return None
            # Only emit contiguous points (LibreVNA sends point_num sequentially 0..N-1)
            hi = min(self._buf_last_idx, self._buf_seen - 1)
            if hi <= last_emitted or hi >= self._buf_n - 1:
                return None
            lo = last_emitted + 1
            s = self._active_settings
            return RawProgress(
                offset=lo,
                total_points=self._buf_n,
                start_hz=float(s.f_start),
                stop_hz=float(s.f_stop),
                frequencies_hz=self._buf_freq[lo : hi + 1].copy(),
                s11=self._buf_s11[lo : hi + 1].copy(),
                s21=self._buf_s21[lo : hi + 1].copy(),
                s12=self._buf_s12[lo : hi + 1].copy(),
                s22=self._buf_s22[lo : hi + 1].copy(),
                power_dbm=s.power_dbm,
                excited_ports=s.excited_ports,
                log_sweep=s.log_sweep,
            )

    def _estimate_sweep_timeout(self, settings: SweepSettings | None) -> float:
        if settings is None:
            return max(10.0, self.timeout)
        per_point_s = (1.0 / max(1, settings.if_bandwidth)) + (settings.dwell_time_us * 1e-6) + 0.001
        est = settings.points * len(settings.excited_ports) * per_point_s
        return max(10.0, est * 4.0 + 5.0)

    def sweep_once(
        self,
        settings: SweepSettings,
        *,
        timeout: float | None = None,
        on_progress: Callable[[RawProgress], None] | None = None,
        abort_check: Callable[[], bool] | None = None,
    ) -> RawSweep | None:
        """Execute one deterministic sweep (auto-segmenting if points > hardware limit)."""
        max_pts = self.device_info.limits_max_points if self.device_info else DEFAULT_MAX_POINTS
        if settings.points <= max_pts:
            standby_settings = replace(settings, standby=True)
            if self._aborted_in_flight or self._active_settings != standby_settings:
                self.configure_sweep(standby_settings)
            self.initiate_sweep()
            return self.read_sweep(timeout=timeout, on_progress=on_progress, abort_check=abort_check)
        return self._sweep_segmented(settings, max_pts, timeout=timeout, on_progress=on_progress, abort_check=abort_check)

    def _sweep_segmented(
        self,
        settings: SweepSettings,
        max_pts: int,
        *,
        timeout: float | None = None,
        on_progress: Callable[[RawProgress], None] | None = None,
        abort_check: Callable[[], bool] | None = None,
    ) -> RawSweep | None:
        t0 = time.monotonic()
        total = settings.points
        if settings.log_sweep:
            full_freqs = np.geomspace(settings.f_start, settings.f_stop, total)
        else:
            full_freqs = np.linspace(settings.f_start, settings.f_stop, total)
        out_f = np.zeros(total, dtype=np.float64)
        out_s11 = np.zeros(total, dtype=np.complex128)
        out_s21 = np.zeros(total, dtype=np.complex128)
        out_s12 = np.zeros(total, dtype=np.complex128)
        out_s22 = np.zeros(total, dtype=np.complex128)

        idx = 0
        while idx < total:
            if abort_check is not None and abort_check():
                return None
            rem = total - idx
            seg_n = min(max_pts, rem)
            # Firmware requires points >= 2; overlap 1 point on final 1-point tail
            overlap = 0
            if seg_n == 1:
                idx -= 1
                seg_n = 2
                overlap = 1
            f0 = int(round(full_freqs[idx]))
            f1 = int(round(full_freqs[idx + seg_n - 1]))
            seg_cfg = replace(settings, f_start=f0, f_stop=f1, points=seg_n, standby=True)
            self.configure_sweep(seg_cfg)
            self.initiate_sweep()

            seg_base = idx
            seg_ov = overlap

            def _seg_cb(ch: RawProgress) -> None:
                if on_progress is None:
                    return
                cut = max(0, seg_ov - ch.offset)
                if cut >= len(ch.frequencies_hz):
                    return
                on_progress(RawProgress(
                    offset=seg_base + ch.offset + cut,
                    total_points=total,
                    start_hz=float(settings.f_start),
                    stop_hz=float(settings.f_stop),
                    frequencies_hz=ch.frequencies_hz[cut:],
                    s11=ch.s11[cut:],
                    s21=ch.s21[cut:],
                    s12=ch.s12[cut:],
                    s22=ch.s22[cut:],
                    power_dbm=settings.power_dbm,
                    excited_ports=settings.excited_ports,
                    log_sweep=settings.log_sweep,
                ))

            seg = self.read_sweep(
                timeout=timeout,
                on_progress=_seg_cb if on_progress is not None else None,
                abort_check=abort_check,
            )
            if seg is None:
                return None
            dst = idx + overlap
            out_f[dst : idx + seg_n] = seg.frequencies_hz[overlap:]
            out_s11[dst : idx + seg_n] = seg.s11[overlap:]
            out_s21[dst : idx + seg_n] = seg.s21[overlap:]
            out_s12[dst : idx + seg_n] = seg.s12[overlap:]
            out_s22[dst : idx + seg_n] = seg.s22[overlap:]
            idx += seg_n
            if on_progress is not None and idx < total:
                on_progress(RawProgress(
                    offset=dst,
                    total_points=total,
                    start_hz=float(settings.f_start),
                    stop_hz=float(settings.f_stop),
                    frequencies_hz=seg.frequencies_hz[overlap:],
                    s11=seg.s11[overlap:],
                    s21=seg.s21[overlap:],
                    s12=seg.s12[overlap:],
                    s22=seg.s22[overlap:],
                    power_dbm=settings.power_dbm,
                    excited_ports=settings.excited_ports,
                    log_sweep=settings.log_sweep,
                ))

        return RawSweep(
            frequencies_hz=out_f,
            s11=out_s11,
            s21=out_s21,
            s12=out_s12,
            s22=out_s22,
            duration_s=time.monotonic() - t0,
            power_dbm=settings.power_dbm,
            excited_ports=settings.excited_ports,
        )

    # -- background USB reader thread ---------------------------------------------------

    def _reader_loop(self) -> None:
        decoder = PacketDecoder()
        log_buf = b""
        while not self._stop_reader.is_set():
            try:
                chunk = self._transport.read_data(timeout_ms=40)
            except Exception as exc:
                if not self._stop_reader.is_set():
                    self._reader_error = control_error(exc)
                    self._ack_event.set()
                    self._info_event.set()
                    self._status_event.set()
                break
            if chunk:
                if self._trace:
                    self._trace("rx", chunk)
                for pkt_type, payload in decoder.feed(chunk):
                    self._dispatch_packet(pkt_type, payload)
            # Periodically drain debug log endpoint so EP 0x82 never stalls
            try:
                lchunk = self._transport.read_log(timeout_ms=1)
                if lchunk:
                    log_buf += lchunk
                    while b"\n" in log_buf:
                        line, log_buf = log_buf.split(b"\n", 1)
                        text = line.decode("ascii", "replace").strip()
                        if text:
                            self.recent_logs.append(text)
            except Exception:
                pass

    def _dispatch_packet(self, pkt_type: int, payload: bytes) -> None:
        if pkt_type == int(PacketType.ACK):
            self._ack_result = "ack"
            self._ack_event.set()
            return
        if pkt_type == int(PacketType.NACK):
            self._ack_result = "nack"
            self._ack_event.set()
            return
        if pkt_type == int(PacketType.DEVICE_INFO):
            try:
                self.device_info = unpack_device_info(payload)
                self._info_event.set()
            except ControlError:
                pass
            return
        if pkt_type == int(PacketType.DEVICE_STATUS):
            try:
                st = unpack_device_status(payload)
                # Firmware only populates PLL temps/flags when Idle or at end-of-sweep (Hardware.cpp:341);
                # a RequestDeviceStatus while in standby VNA mode leaves them 0 and only updates temp_MCU.
                if (
                    self.device_status is not None
                    and not st.fpga_configured
                    and st.temp_source_c == 0
                    and st.temp_lo1_c == 0
                ):
                    st = replace(self.device_status, temp_mcu_c=st.temp_mcu_c)
                self.device_status = st
                self._status_event.set()
            except ControlError:
                pass
            return
        if pkt_type == int(PacketType.VNA_DATAPOINT):
            with self._sweep_lock:
                if self._discard_datapoints or self._active_settings is None or self._buf_freq is None:
                    return
                try:
                    dp: VNADatapoint = unpack_vna_datapoint(payload, self._port_stage_map)
                except ControlError:
                    return
                idx = dp.point_num
                if idx < 0 or idx >= self._buf_n:
                    return
                if idx == 0:
                    self._sweep_start_t = time.monotonic()
                    self._buf_seen = 0
                    self._buf_last_idx = -1
                self._buf_freq[idx] = float(dp.frequency_hz)
                self._buf_s11[idx] = dp.s11
                self._buf_s21[idx] = dp.s21
                self._buf_s12[idx] = dp.s12
                self._buf_s22[idx] = dp.s22
                self._buf_seen += 1
                if idx > self._buf_last_idx:
                    self._buf_last_idx = idx
                if idx == self._buf_n - 1:
                    if self._buf_seen >= self._buf_n:
                        sweep = RawSweep(
                            frequencies_hz=self._buf_freq.copy(),
                            s11=self._buf_s11.copy(),
                            s21=self._buf_s21.copy(),
                            s12=self._buf_s12.copy(),
                            s22=self._buf_s22.copy(),
                            duration_s=max(0.0, time.monotonic() - self._sweep_start_t),
                            power_dbm=self._active_settings.power_dbm,
                            excited_ports=self._active_settings.excited_ports,
                        )
                        self._buf_seen = 0
                        self._buf_last_idx = -1
                        if self._completed.full():
                            try:
                                self._completed.get_nowait()
                            except queue.Empty:
                                pass
                        self._completed.put_nowait(sweep)
                    else:
                        # Final sweep point arrived with dropped/stale earlier point(s): signal fast retry
                        self._buf_seen = 0
                        self._buf_last_idx = -1
                        self._incomplete_event.set()
