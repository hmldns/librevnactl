"""LibreVNA USB binary protocol v14 framing, struct codecs, and RF value parsers.

Derived from jankae/LibreVNA Software/VNA_embedded/Application/Communication/{Protocol.hpp,Protocol.cpp,PacketConstants.h}.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import IntEnum
import math
import re
import struct
import zlib

from .errors import ControlError

# Official LibreVNA USB VID:PID pairs (product string must be "VNA")
VID_PIDS: tuple[tuple[int, int], ...] = (
    (0x1209, 0x4121),  # Current pid.codes VID/PID
    (0x0483, 0x4121),  # Transitional ST VID + LibreVNA PID
    (0x0483, 0x564E),  # Legacy ST VID + "VN" PID
)
PRODUCT_NAME = "VNA"
PROTOCOL_VERSION = 14

EP_DATA_OUT = 0x01
EP_DATA_IN = 0x81
EP_LOG_IN = 0x82

HEADER_BYTE = 0x5A
OVERHEAD_LEN = 8
MAX_PACKET_LEN = 522  # sizeof(PacketInfo) * 2

# Hardware defaults / limits for LibreVNA V1 (overridden by live DeviceInfo)
DEFAULT_MIN_HZ = 100_000
DEFAULT_MAX_HZ = 6_000_000_000
DEFAULT_MAX_HARMONIC_HZ = 18_000_000_000
DEFAULT_MIN_IFBW = 6
DEFAULT_MAX_IFBW = 50_000
DEFAULT_MAX_POINTS = 4501
DEFAULT_MIN_POWER_DBM = -40.0
DEFAULT_MAX_POWER_DBM = 0.0
DEFAULT_MAX_DWELL_US = 10_239

POINT_CHOICES = (51, 101, 201, 301, 401, 501, 801, 1001, 2001, 4501)
IFBW_CHOICES = (10, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000)


class PacketType(IntEnum):
    NONE = 0
    SWEEP_SETTINGS = 2
    MANUAL_STATUS = 3
    MANUAL_CONTROL = 4
    DEVICE_INFO = 5
    FIRMWARE_PACKET = 6
    ACK = 7
    CLEAR_FLASH = 8
    PERFORM_FIRMWARE_UPDATE = 9
    NACK = 10
    REFERENCE = 11
    GENERATOR = 12
    SPECTRUM_ANALYZER_SETTINGS = 13
    SPECTRUM_ANALYZER_RESULT = 14
    REQUEST_DEVICE_INFO = 15
    REQUEST_SOURCE_CAL = 16
    REQUEST_RECEIVER_CAL = 17
    SOURCE_CAL_POINT = 18
    RECEIVER_CAL_POINT = 19
    SET_IDLE = 20
    REQUEST_FREQUENCY_CORRECTION = 21
    FREQUENCY_CORRECTION = 22
    REQUEST_DEVICE_CONFIGURATION = 23
    DEVICE_CONFIGURATION = 24
    DEVICE_STATUS = 25
    REQUEST_DEVICE_STATUS = 26
    VNA_DATAPOINT = 27
    SET_TRIGGER = 28
    CLEAR_TRIGGER = 29
    STOP_STATUS_UPDATES = 30
    START_STATUS_UPDATES = 31
    INITIATE_SWEEP = 32
    PERFORM_ACTION = 33
    RESET_DEVICE_CONFIGURATION = 34


# Never allow transmitting packets that erase/write firmware or factory calibration flash.
DANGEROUS_TX_TYPES = frozenset({
    PacketType.FIRMWARE_PACKET,
    PacketType.CLEAR_FLASH,
    PacketType.PERFORM_FIRMWARE_UPDATE,
    PacketType.SOURCE_CAL_POINT,
    PacketType.RECEIVER_CAL_POINT,
    PacketType.FREQUENCY_CORRECTION,
    PacketType.DEVICE_CONFIGURATION,
    PacketType.PERFORM_ACTION,
})


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def encode_packet(pkt_type: PacketType, payload: bytes = b"") -> bytes:
    if pkt_type in DANGEROUS_TX_TYPES:
        raise ControlError("refused", f"refusing to send flash/dangerous packet type {pkt_type.name}")
    total_len = OVERHEAD_LEN + len(payload)
    if total_len > MAX_PACKET_LEN:
        raise ControlError("protocol", f"packet too large: {total_len} bytes")
    body = struct.pack("<BHB", HEADER_BYTE, total_len, int(pkt_type)) + payload
    crc = 0 if pkt_type == PacketType.VNA_DATAPOINT else (zlib.crc32(body) & 0xFFFFFFFF)
    return body + struct.pack("<I", crc)


class PacketDecoder:
    """Streaming binary frame decoder matching LibreVNA Protocol::DecodeBuffer."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self.dropped_bytes = 0
        self.crc_errors = 0

    def feed(self, chunk: bytes) -> list[tuple[int, bytes]]:
        if chunk:
            self._buf.extend(chunk)
        packets: list[tuple[int, bytes]] = []
        buf = self._buf
        while len(buf) >= 4:
            if buf[0] != HEADER_BYTE:
                idx = buf.find(HEADER_BYTE)
                if idx < 0:
                    self.dropped_bytes += len(buf)
                    buf.clear()
                    break
                self.dropped_bytes += idx
                del buf[:idx]
                if len(buf) < 4:
                    break
            length = struct.unpack_from("<H", buf, 1)[0]
            if length < OVERHEAD_LEN or length > MAX_PACKET_LEN:
                self.dropped_bytes += 1
                del buf[0]
                continue
            if len(buf) < length:
                break
            pkt_type = buf[3]
            crc_wire = struct.unpack_from("<I", buf, length - 4)[0]
            if pkt_type == int(PacketType.VNA_DATAPOINT):
                ok = crc_wire == 0
            else:
                ok = crc_wire == (zlib.crc32(memoryview(buf)[: length - 4]) & 0xFFFFFFFF)
            if not ok:
                self.crc_errors += 1
                self.dropped_bytes += 1
                del buf[0]
                continue
            payload = bytes(buf[4 : length - 4])
            packets.append((pkt_type, payload))
            del buf[:length]
        return packets

    def clear(self) -> None:
        self._buf.clear()


@dataclass(frozen=True)
class SweepSettings:
    f_start: int
    f_stop: int
    points: int = 501
    if_bandwidth: int = 1000
    power_dbm: float = -10.0
    power_stop_dbm: float | None = None
    standby: bool = False
    suppress_peaks: bool = True
    fixed_power: bool = True
    log_sweep: bool = False
    excited_ports: tuple[int, ...] = (1, 2)
    dwell_time_us: int = 0
    sync_mode: int = 0
    sync_master: bool = False

    def port_stage_map(self) -> dict[int, int]:
        return {port: stage for stage, port in enumerate(self.excited_ports)}

    def pack(self) -> bytes:
        if self.points < 2 or self.points > DEFAULT_MAX_POINTS:
            raise ControlError("invalid_argument", f"hardware points must be 2..{DEFAULT_MAX_POINTS}")
        if self.if_bandwidth < 1:
            raise ControlError("invalid_argument", "if_bandwidth must be positive")
        if self.log_sweep and self.f_start < 1:
            raise ControlError("invalid_argument", "log sweep requires f_start >= 1 Hz")
        if not self.excited_ports or any(p not in (1, 2) for p in self.excited_ports):
            raise ControlError("invalid_argument", "excited_ports must be a non-empty subset of (1, 2)")
        if self.dwell_time_us < 0 or self.dwell_time_us > DEFAULT_MAX_DWELL_US:
            raise ControlError("invalid_argument", f"dwell_time_us must be 0..{DEFAULT_MAX_DWELL_US}")

        p_start_cdbm = int(round(self.power_dbm * 100))
        p_stop_cdbm = int(round((self.power_dbm if self.power_stop_dbm is None else self.power_stop_dbm) * 100))
        fixed_power = self.fixed_power and (p_start_cdbm == p_stop_cdbm)

        flags = (
            (1 if self.standby else 0)
            | ((1 if self.sync_master else 0) << 1)
            | ((1 if self.suppress_peaks else 0) << 2)
            | ((1 if fixed_power else 0) << 3)
            | ((1 if self.log_sweep else 0) << 4)
            | ((self.sync_mode & 0x3) << 5)
        )
        n_stages = len(self.excited_ports)
        stage_map = self.port_stage_map()
        p1_stage = stage_map.get(1, n_stages)
        p2_stage = stage_map.get(2, n_stages)
        p3_stage = n_stages
        p4_stage = n_stages
        stages_word = (
            ((n_stages - 1) & 0x7)
            | ((p1_stage & 0x7) << 3)
            | ((p2_stage & 0x7) << 6)
            | ((p3_stage & 0x7) << 9)
            | ((p4_stage & 0x7) << 12)
        )
        return struct.pack(
            "<QQHIhBHhH",
            int(self.f_start),
            int(self.f_stop),
            int(self.points),
            int(self.if_bandwidth),
            p_start_cdbm,
            flags,
            stages_word,
            p_stop_cdbm,
            int(self.dwell_time_us),
        )


@dataclass(frozen=True)
class ReferenceSettings:
    ref_in: str = "internal"  # "internal", "external", "auto"
    ref_out_hz: int = 0       # 0, 10_000_000, 100_000_000

    def pack(self) -> bytes:
        if self.ref_in not in ("internal", "external", "auto"):
            raise ControlError("invalid_argument", "ref_in must be internal, external or auto")
        if self.ref_out_hz not in (0, 10_000_000, 100_000_000):
            raise ControlError("invalid_argument", "ref_out_hz must be 0, 10000000 or 100000000")
        auto_sw = 1 if self.ref_in == "auto" else 0
        use_ext = 1 if self.ref_in == "external" else 0
        flags = auto_sw | (use_ext << 1)
        return struct.pack("<IB", self.ref_out_hz, flags)


@dataclass(frozen=True)
class DeviceInfo:
    protocol_version: int
    fw_major: int
    fw_minor: int
    fw_patch: int
    hardware_version: int
    hw_revision: str
    limits_min_freq: int
    limits_max_freq: int
    limits_min_ifbw: int
    limits_max_ifbw: int
    limits_max_points: int
    limits_cdbm_min: int
    limits_cdbm_max: int
    limits_min_rbw: int
    limits_max_rbw: int
    limits_max_amplitude_points: int
    limits_max_freq_harmonic: int
    num_ports: int
    limits_max_dwell_time: int

    @property
    def firmware(self) -> str:
        return f"{self.fw_major}.{self.fw_minor}.{self.fw_patch}"

    @property
    def model(self) -> str:
        names = {0x01: "LibreVNA", 0xD0: "LibreVNA-HAR0", 0xE0: "LibreVNA-SAP1", 0xE1: "LibreVNA-RSG1"}
        base = names.get(self.hardware_version, f"LibreVNA-0x{self.hardware_version:02X}")
        return f"{base} Rev {self.hw_revision}" if self.hw_revision else base

    def as_dict(self) -> dict:
        return {
            "model": self.model,
            "firmware": self.firmware,
            "protocol_version": self.protocol_version,
            "hardware_version": self.hardware_version,
            "hw_revision": self.hw_revision,
            "num_ports": self.num_ports,
            "limits": {
                "min_hz": self.limits_min_freq,
                "max_hz": self.limits_max_freq,
                "max_harmonic_hz": self.limits_max_freq_harmonic,
                "min_ifbw_hz": self.limits_min_ifbw,
                "max_ifbw_hz": self.limits_max_ifbw,
                "max_points": self.limits_max_points,
                "min_power_dbm": self.limits_cdbm_min / 100.0,
                "max_power_dbm": self.limits_cdbm_max / 100.0,
                "max_dwell_us": self.limits_max_dwell_time,
            },
        }


def unpack_device_info(payload: bytes) -> DeviceInfo:
    if len(payload) < 57:
        raise ControlError("protocol", f"DeviceInfo payload too short: {len(payload)} bytes")
    vals = struct.unpack_from("<HBBBBcQQIIHhhIIBQBH", payload, 0)
    rev = vals[5].decode("ascii", "replace")
    return DeviceInfo(
        protocol_version=vals[0],
        fw_major=vals[1],
        fw_minor=vals[2],
        fw_patch=vals[3],
        hardware_version=vals[4],
        hw_revision=rev if rev.isprintable() and rev != "\x00" else "",
        limits_min_freq=vals[6],
        limits_max_freq=vals[7],
        limits_min_ifbw=vals[8],
        limits_max_ifbw=vals[9],
        limits_max_points=vals[10],
        limits_cdbm_min=vals[11],
        limits_cdbm_max=vals[12],
        limits_min_rbw=vals[13],
        limits_max_rbw=vals[14],
        limits_max_amplitude_points=vals[15],
        limits_max_freq_harmonic=vals[16],
        num_ports=vals[17],
        limits_max_dwell_time=vals[18],
    )


@dataclass(frozen=True)
class DeviceStatus:
    ext_ref_available: bool
    ext_ref_in_use: bool
    fpga_configured: bool
    source_locked: bool
    lo1_locked: bool
    adc_overload: bool
    unlevel: bool
    temp_source_c: int
    temp_lo1_c: int
    temp_mcu_c: int

    def as_dict(self) -> dict:
        return {
            "ext_ref_available": self.ext_ref_available,
            "ext_ref_in_use": self.ext_ref_in_use,
            "fpga_configured": self.fpga_configured,
            "source_locked": self.source_locked,
            "lo1_locked": self.lo1_locked,
            "adc_overload": self.adc_overload,
            "unlevel": self.unlevel,
            "temp_source_c": self.temp_source_c,
            "temp_lo1_c": self.temp_lo1_c,
            "temp_mcu_c": self.temp_mcu_c,
        }


def unpack_device_status(payload: bytes) -> DeviceStatus:
    if len(payload) < 4:
        raise ControlError("protocol", f"DeviceStatus payload too short: {len(payload)} bytes")
    flags, t_src, t_lo1, t_mcu = struct.unpack_from("<BBBB", payload, 0)
    return DeviceStatus(
        ext_ref_available=bool(flags & 0x01),
        ext_ref_in_use=bool(flags & 0x02),
        fpga_configured=bool(flags & 0x04),
        source_locked=bool(flags & 0x08),
        lo1_locked=bool(flags & 0x10),
        adc_overload=bool(flags & 0x20),
        unlevel=bool(flags & 0x40),
        temp_source_c=t_src,
        temp_lo1_c=t_lo1,
        temp_mcu_c=t_mcu,
    )


@dataclass(frozen=True)
class VNADatapoint:
    point_num: int
    frequency_hz: int
    power_dbm: float
    s11: complex
    s21: complex
    s12: complex
    s22: complex


def unpack_vna_datapoint(payload: bytes, port_stage_map: dict[int, int]) -> VNADatapoint:
    if len(payload) < 12 or (len(payload) - 12) % 9 != 0:
        raise ControlError("protocol", f"Invalid VNADatapoint payload length: {len(payload)}")
    freq_hz, cdbm, point_num = struct.unpack_from("<QhH", payload, 0)
    n_vals = (len(payload) - 12) // 9
    reals = struct.unpack_from(f"<{n_vals}f", payload, 12)
    imags = struct.unpack_from(f"<{n_vals}f", payload, 12 + 4 * n_vals)
    descrs = payload[12 + 8 * n_vals : 12 + 9 * n_vals]

    # Separate references (bit 4 set) and receivers (bit 4 clear) by (stage, port_bit)
    refs: dict[tuple[int, int], complex] = {}
    rcvs: dict[tuple[int, int], complex] = {}
    for k in range(n_vals):
        d = descrs[k]
        stage = (d >> 5) & 0x07
        is_ref = bool(d & 0x10)
        val = complex(reals[k], imags[k])
        for port in (1, 2):
            if d & (1 << (port - 1)):
                if is_ref:
                    refs[(stage, port)] = val
                else:
                    rcvs[(stage, port)] = val

    s = {"S11": 0j, "S21": 0j, "S12": 0j, "S22": 0j}
    for src_port, stage in port_stage_map.items():
        ref = refs.get((stage, src_port), 0j)
        if abs(ref) < 1e-30:
            continue
        for rcv_port in (1, 2):
            inp = rcvs.get((stage, rcv_port))
            if inp is not None:
                s[f"S{rcv_port}{src_port}"] = inp / ref

    return VNADatapoint(
        point_num=point_num,
        frequency_hz=freq_hz,
        power_dbm=cdbm / 100.0,
        s11=s["S11"],
        s21=s["S21"],
        s12=s["S12"],
        s22=s["S22"],
    )


# -- Human-friendly parsers & formatters (matching nanovnactl / tinysactl) ---------------

_FREQ_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([kKmMgG]?)(?:[hH][zZ])?\s*$")
_UNIT_MULT = {"": 1.0, "k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6, "g": 1e9, "G": 1e9}


def parse_frequency(value) -> int:
    if isinstance(value, bool):
        raise ValueError("frequency cannot be boolean")
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value < 0:
            raise ValueError("frequency must be non-negative and finite")
        return int(round(value))
    if not isinstance(value, str):
        raise ValueError(f"invalid frequency: {value!r}")
    match = _FREQ_RE.match(value)
    if not match:
        raise ValueError(f"invalid frequency {value!r}; try e.g. 5.8G, 400M, 100k")
    num = float(match.group(1))
    mult = _UNIT_MULT[match.group(2)]
    hz = num * mult
    if not math.isfinite(hz) or hz < 0:
        raise ValueError("frequency must be non-negative and finite")
    return int(round(hz))


def format_frequency(hz: float, decimals: int = 3, *, unit: bool = False) -> str:
    abs_hz = abs(hz)
    if abs_hz >= 1e9:
        scale, suffix = 1e9, "GHz" if unit else "G"
    elif abs_hz >= 1e6:
        scale, suffix = 1e6, "MHz" if unit else "M"
    elif abs_hz >= 1e3:
        scale, suffix = 1e3, "kHz" if unit else "k"
    else:
        scale, suffix = 1.0, "Hz" if unit else ""
    text = f"{hz / scale:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    sep = " " if unit and suffix else ""
    return f"{text}{sep}{suffix}"


def format_frequency_fixed(hz: float, decimals: int = 4, *, unit: bool = True) -> str:
    """Fixed-width frequency string (keeps trailing zeros) so live readouts never jump."""
    abs_hz = abs(hz)
    if abs_hz >= 1e9:
        scale, suffix = 1e9, "GHz" if unit else "G"
    elif abs_hz >= 1e6:
        scale, suffix = 1e6, "MHz" if unit else "M"
    elif abs_hz >= 1e3:
        scale, suffix = 1e3, "kHz" if unit else "k"
    else:
        scale, suffix = 1.0, "Hz" if unit else " "
    num_w = 4 + (decimals + 1 if decimals > 0 else 0)
    if unit:
        return f"{hz / scale:{num_w}.{decimals}f} {suffix:<3s}"
    return f"{hz / scale:{num_w}.{decimals}f}{suffix}"


def parse_ifbw(value) -> int:
    hz = parse_frequency(value)
    if hz < 1:
        raise ValueError("IF bandwidth must be positive")
    return hz


def parse_power_dbm(value) -> float:
    if isinstance(value, bool):
        raise ValueError("power cannot be boolean")
    if isinstance(value, (int, float)):
        val = float(value)
    elif isinstance(value, str):
        cleaned = value.strip().lower().removesuffix("dbm").removesuffix("db").strip()
        val = float(cleaned)
    else:
        raise ValueError(f"invalid power: {value!r}")
    if not math.isfinite(val):
        raise ValueError("power must be finite")
    return round(val, 2)


def parse_time_s(value) -> float:
    """Parse electrical delay like '120p', '1.5ns', '0.2u', '0' -> seconds."""
    if isinstance(value, bool):
        raise ValueError("delay cannot be boolean")
    if isinstance(value, (int, float)):
        val = float(value)
        if not math.isfinite(val):
            raise ValueError("delay must be finite")
        return val
    if not isinstance(value, str):
        raise ValueError(f"invalid delay: {value!r}")
    m = re.match(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(ps|p|ns|n|us|u|ms|m|s)?\s*$", value.strip(), re.I)
    if not m:
        raise ValueError(f"invalid delay {value!r}; try e.g. 50ps, 1.2ns, 0")
    mult = {"": 1.0, "s": 1.0, "ms": 1e-3, "m": 1e-3, "us": 1e-6, "u": 1e-6,
            "ns": 1e-9, "n": 1e-9, "ps": 1e-12, "p": 1e-12}[(m.group(2) or "").lower()]
    return float(m.group(1)) * mult
