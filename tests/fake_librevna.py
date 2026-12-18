"""Protocol-level fake LibreVNA USB transport speaking authentic binary Protocol v14."""
from __future__ import annotations

import math
import queue
import struct
import numpy as np

from librevnactl.errors import ControlError
from librevnactl.protocol import (
    PROTOCOL_VERSION,
    PacketDecoder,
    PacketType,
    encode_packet,
)


def pack_device_info(*, max_points: int = 4501, proto_ver: int = PROTOCOL_VERSION) -> bytes:
    return struct.pack(
        "<HBBBBcQQIIHhhIIBQBH",
        proto_ver, 1, 6, 5, 1, b"B",
        0, 6_000_000_000, 6, 50_000, max_points,
        -4000, 0, 13, 111_500, 64, 18_000_000_000, 2, 10_239,
    )


def pack_device_status() -> bytes:
    flags = (1 << 3) | (1 << 4)  # source_locked | LO1_locked
    return struct.pack("<BBBBH", flags, 41, 40, 37, 0)


def pack_vna_datapoint(point_num: int, freq_hz: int, cdbm: int, s11: complex, s21: complex,
                       s12: complex, s22: complex, excited_ports: tuple[int, ...]) -> bytes:
    reals: list[float] = []
    imags: list[float] = []
    descrs: list[int] = []
    ref = 1.0 + 0.2j
    for stage, port in enumerate(excited_ports):
        if port == 1:
            p1, p2 = s11 * ref, s21 * ref
        else:
            p1, p2 = s12 * ref, s22 * ref
        reals.extend([p1.real, p2.real, ref.real])
        imags.extend([p1.imag, p2.imag, ref.imag])
        descrs.extend([
            (stage << 5) | 0x01,
            (stage << 5) | 0x02,
            (stage << 5) | 0x13,
        ])
    n = len(reals)
    payload = struct.pack("<QhH", freq_hz, cdbm, point_num)
    payload += struct.pack(f"<{n}f", *reals)
    payload += struct.pack(f"<{n}f", *imags)
    payload += bytes(descrs)
    return encode_packet(PacketType.VNA_DATAPOINT, payload)


class FakeUSBTransport:
    """In-memory fake USB bulk transport exercising the real PacketDecoder and LibreVNA driver."""

    def __init__(self, *, location=None, serial=None, max_points: int = 4501, proto_ver: int = PROTOCOL_VERSION):
        self.location = location or "1-8"
        self.serial = serial or "FAKE37453479"
        self.actual_location = self.location
        self.actual_serial = self.serial
        self.vid = 0x1209
        self.pid = 0x4121
        self.max_points = max_points
        self.proto_ver = proto_ver
        self._open = False
        self._rx_queue: queue.Queue[bytes] = queue.Queue()
        self._decoder = PacketDecoder()
        self._sweep_cfg = None
        self.seen_commands: list[PacketType] = []
        self.inject_stale_before_ack = False
        self.drop_point_once: int | None = None

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def write(self, data: bytes, timeout_ms: int = 500) -> int:
        if not self._open:
            raise ControlError("disconnected", "closed")
        for ptype, payload in self._decoder.feed(data):
            pt = PacketType(ptype)
            self.seen_commands.append(pt)
            self._handle(pt, payload)
        return len(data)

    def read_data(self, timeout_ms: int = 50) -> bytes:
        if not self._open:
            raise ControlError("disconnected", "closed")
        try:
            return self._rx_queue.get(timeout=timeout_ms / 1000.0)
        except queue.Empty:
            return b""

    def read_log(self, timeout_ms: int = 10) -> bytes:
        return b""

    def _emit_sweep(self) -> None:
        assert self._sweep_cfg is not None
        f0, f1, pts, cdbm, log_sw, excited = self._sweep_cfg
        freqs = np.geomspace(max(1, f0), f1, pts) if log_sw else np.linspace(f0, f1, pts)
        buf = bytearray()
        drop_idx = self.drop_point_once
        self.drop_point_once = None
        for i, f in enumerate(freqs):
            if drop_idx is not None and i == drop_idx:
                continue
            phase = -2.0 * math.pi * f * 1e-9
            s11 = 0.25 * complex(math.cos(phase), math.sin(phase))
            s21 = 0.80 * complex(math.cos(phase * 2), math.sin(phase * 2))
            s12 = 0.79 * complex(math.cos(phase * 2), math.sin(phase * 2))
            s22 = 0.20 * complex(math.cos(phase), -math.sin(phase))
            buf.extend(pack_vna_datapoint(i, int(round(f)), cdbm, s11, s21, s12, s22, excited))
        buf.extend(encode_packet(PacketType.DEVICE_STATUS, pack_device_status()))
        # Emit in realistic USB chunks
        for off in range(0, len(buf), 192):
            self._rx_queue.put(bytes(buf[off : off + 192]))

    def _handle(self, pt: PacketType, payload: bytes) -> None:
        if pt == PacketType.REQUEST_DEVICE_INFO:
            self._rx_queue.put(encode_packet(PacketType.ACK))
            self._rx_queue.put(encode_packet(PacketType.DEVICE_INFO, pack_device_info(max_points=self.max_points, proto_ver=self.proto_ver)))
        elif pt == PacketType.REQUEST_DEVICE_STATUS:
            self._rx_queue.put(encode_packet(PacketType.ACK))
            self._rx_queue.put(encode_packet(PacketType.DEVICE_STATUS, pack_device_status()))
        elif pt == PacketType.SET_IDLE:
            self._sweep_cfg = None
            self._rx_queue.put(encode_packet(PacketType.ACK))
        elif pt == PacketType.REFERENCE:
            self._rx_queue.put(encode_packet(PacketType.ACK))
        elif pt == PacketType.SWEEP_SETTINGS:
            f0, f1, pts, _ifbw, cdbm, flags, stages_word, _cdbm2, _dwell = struct.unpack("<QQHIhBHhH", payload)
            standby = bool(flags & 1)
            log_sw = bool(flags & (1 << 4))
            n_stages = (stages_word & 0x7) + 1
            p1s = (stages_word >> 3) & 0x7
            p2s = (stages_word >> 6) & 0x7
            excited = []
            for s in range(n_stages):
                if p1s == s:
                    excited.append(1)
                if p2s == s:
                    excited.append(2)
            self._sweep_cfg = (f0, f1, pts, cdbm, log_sw, tuple(excited))
            if self.inject_stale_before_ack:
                # Stale datapoint from an old sweep arriving right before Ack
                self._rx_queue.put(pack_vna_datapoint(0, 123_456, cdbm, 0.99 + 0j, 0j, 0j, 0j, (1, 2)))
            self._rx_queue.put(encode_packet(PacketType.ACK))
            if not standby:
                self._emit_sweep()
        elif pt == PacketType.INITIATE_SWEEP:
            if self._sweep_cfg is None:
                self._rx_queue.put(encode_packet(PacketType.NACK))
            else:
                self._rx_queue.put(encode_packet(PacketType.ACK))
                self._emit_sweep()
        else:
            self._rx_queue.put(encode_packet(PacketType.NACK))
