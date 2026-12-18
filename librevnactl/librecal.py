"""Passive sysfs LibreCAL discovery, dual-transport SCPI driver, and format-3 Touchstone calkit builder.

Aligned with upstream jankae/LibreCAL (`SCPI.cpp`, `Touchstone.cpp`, `usb.c`) and
jankae/LibreVNA (`Calibration/LibreCAL/caldevice.cpp`, `librecaldialog.cpp`, `usbdevice.cpp`).
"""
from __future__ import annotations

import cmath
import ctypes
from dataclasses import dataclass, field
import fcntl
import hashlib
import math
import os
from pathlib import Path
import re
import select
import struct
import termios
import threading
import time
import tty

from .errors import ControlError
from .usb import (
    LIBUSB_ERROR_TIMEOUT,
    LIBUSB_SUCCESS,
    SYSFS_USB,
    _DeviceDescriptor,
    _device_location,
    _load_libusb,
    _read_sysfs,
    _usb_error,
)

LIBRECAL_VID_PIDS: tuple[tuple[int, int], ...] = (
    (0x1209, 0x4122),
    (0x0483, 0x4122),
)
LIBRECAL_PRODUCT = "LibreCAL"
LIBRECAL_VENDOR_INTERFACE = 2
LIBRECAL_EP_OUT = 0x03
LIBRECAL_EP_IN = 0x83

STANDARDS = ("NONE", "OPEN", "SHORT", "LOAD", "THROUGH")
SETTLE_SECONDS = 0.05

# Hard safety guardrail: never transmit destructive, bootloader, flash-write, or heater-override SCPI commands.
_BLOCKED_CMD_ROOTS = frozenset({
    "BOOT",
    "BOOTLOADER",
    "FACT",
    "FACTORY",
})
_BLOCKED_COEFF_WRITES = frozenset({
    "CREATE",
    "DEL",
    "DELETE",
    "ADD",
    "ADD_COMMENT",
    "FIN",
    "FINISH",
})

# Upstream jankae/LibreVNA caldevice.cpp list of early LibreCAL serials potentially affected by THRU delay erratum.
FACTORY_PROBLEM_SERIALS = frozenset({
    "5mNkR0s+NzMA", "5mNkR0s2DTcA", "5mNkR0s2gzcA", "5mNkR0s2HTMA", "5mNkR0s2STMA",
    "5mNkR0s3pzcA", "5mNkR0s8ijcA", "5mNkR0s9jjMA", "5mNkR0sGdCsA", "5mNkR0slqjEA",
    "5mNkR0srVDMA", "5mNkR0sssjcA", "5mNkR0suHDcA", "5mNkR0svOTcA", "5mNkR0svrzcA",
    "5mNkR0swkTcA", "5mNkR0s_JzMA", "5mNkR0t+HTUA", "5mNkR0t+JzcA", "5mNkR0t+mjUA",
    "5mNkR0t0IzIA", "5mNkR0t0TjAA", "5mNkR0t1bTAA", "5mNkR0t1cjUA", "5mNkR0t1HDAA",
    "5mNkR0t2oTIA", "5mNkR0t2rTAA", "5mNkR0t2uyoA", "5mNkR0t3HC0A", "5mNkR0t3HjIA",
    "5mNkR0t3MS0A", "5mNkR0t3vC0A", "5mNkR0t3VzUA", "5mNkR0t4aS0A", "5mNkR0t4nDUA",
    "5mNkR0t5fDcA", "5mNkR0t6cDcA", "5mNkR0t9kzcA", "5mNkR0t9OTcA", "5mNkR0t9UTUA",
    "5mNkR0tbPTUA", "5mNkR0tbqTUA", "5mNkR0tcHzUA", "5mNkR0tctDUA", "5mNkR0tcwjcA",
    "5mNkR0tdrDUA", "5mNkR0telDUA", "5mNkR0tgaTkA", "5mNkR0tgRzcA", "5mNkR0tgWTkA",
    "5mNkR0tikTUA", "5mNkR0tivDcA", "5mNkR0tIXS8A", "5mNkR0tLOTkA", "5mNkR0tqtTkA",
    "5mNkR0tshS0A", "5mNkR0tsnioA", "5mNkR0tSOzQA", "5mNkR0tSqjQA", "5mNkR0tThjUA",
    "5mNkR0tTxTUA", "5mNkR0tuVS0A", "5mNkR0tvGC0A", "5mNkR0tvYyoA", "5mNkR0tWljIA",
    "5mNkR0tXMDIA", "5mNkR0t_UzUA", "5mNkR0uBiC0A", "5mNkR0uBNS0A", "5mNkR0uCPTYA",
    "5mNkR0uCrTYA", "5mNkR0uDgDIA", "5mNkR0uFjTUA", "5mNkR0uFTjUA", "5mNkR0ugbCoA",
    "5mNkR0uGIy0A", "5mNkR0uGkzUA", "5mNkR0uGpi0A", "5mNkR0uGRC0A", "5mNkR0uGrjUA",
    "5mNkR0uGSzUA", "5mNkR0uGVCoA", "5mNkR0uHIyoA", "5mNkR0uHJjUA", "5mNkR0uHmC0A",
    "5mNkR0uHpzUA", "5mNkR0uHTzUA", "5mNkR0uIdzUA", "5mNkR0uIPDYA", "5mNkR0uIpy0A",
    "5mNkR0uIqioA", "5mNkR0uISioA", "5mNkR0uITjUA", "5mNkR0uIVi0A", "5mNkR0uJejYA",
    "5mNkR0uJSDUA", "5mNkR0uKNDYA", "5mNkR0uKnzYA", "5mNkR0uLfTIA", "5mNkR0uLPjIA",
    "5mNkR0uMbTIA", "5mNkR0uNpy0A", "5mNkR0uOTzAA", "5mNkR0uPhTAA", "5mOUNss0EysA",
    "5mOUNss1XisA", "5mOUNsseICwA", "5mOUNssiNiwA", "5mOUNssnISwA", "5mOUNssnIyUA",
    "5mOUNssrmCQA", "5mOUNssRmicA", "5mOUNssUlycA", "5mOUNssURCcA", "5mOUNssvjyQA",
    "5mOUNssvNSUA", "5mOUNssVXSwA", "5mOUNsszOiQA", "5mOUNst9liQA", "5mOUNstAhSsA",
    "5mOUNstFSysA", "5mOUNstFwCsA", "5mOUNstGmCUA", "5mOUNstHaCUA", "5mOUNstJkScA",
    "5mOUNstOxysA", "5mOUNstsYiIA", "5mOUNstYRi0A", "5mOUNsuHqioA", "5mOUNsuhVSgA",
    "5mOUNsuJLSoA", "5mOUNsuJrioA", "5mOUNsuVdCcA", "5mNkR0s1sjMA", "5mNkR0s3MjMA",
    "5mNkR0s3XDcA", "5mNkR0slWjEA", "5mNkR0sxkC8A", "5mNkR0t+bzcA", "5mNkR0t1azIA",
    "5mNkR0taKzUA", "5mNkR0tbbTcA", "5mNkR0tgGTkA", "5mNkR0thGDcA", "5mNkR0thiTcA",
    "5mNkR0thKDcA", "5mNkR0tRYzQA", "5mNkR0tWBTIA", "5mNkR0uCpDYA", "5mNkR0uDXDYA",
    "5mNkR0uJUDUA", "5mNkR0uLfjYA", "5mNkR0uMfjIA",
})

_COEFF_CACHE_LOCK = threading.Lock()
_COEFF_CACHE: dict[tuple[str, str, tuple[int, ...]], "CoefficientSet"] = {}
_LIBRECAL_IO_LOCK = threading.Lock()
_LAST_STATUS_LOCK = threading.Lock()
_LAST_STATUS: dict | None = None


def _librecal_usb_error(rc: int, ctx: str) -> ControlError:
    err = _usb_error(rc, ctx)
    code = "librecal_timeout" if err.code == "timeout" else "librecal_error"
    return ControlError(code, err.message)


def assert_safe_scpi(cmd: str) -> str:
    """Reject destructive LibreCAL SCPI commands (bootloader, factory erase/write, coeff write, heater setpoint)."""
    cleaned = cmd.strip()
    if not cleaned:
        raise ControlError("invalid_argument", "empty SCPI command")
    if "\r" in cleaned or "\n" in cleaned:
        raise ControlError("invalid_argument", "SCPI command must be a single line")
    head = cleaned.split(None, 1)[0].lstrip(":").upper()
    is_query = head.endswith("?")
    parts = head.rstrip("?").split(":")
    root = parts[0] if parts else ""
    if root in _BLOCKED_CMD_ROOTS or root.startswith("BOOT") or root.startswith("FACT"):
        raise ControlError("forbidden", f"refusing to transmit destructive LibreCAL command: {head}")
    if (root.startswith("COEFF")) and len(parts) >= 2 and parts[1] in _BLOCKED_COEFF_WRITES:
        raise ControlError("forbidden", f"refusing to transmit LibreCAL coefficient-write command: {head}")
    if (root in ("TEMP", "TEMPERATURE") or root.startswith("TEMP")) and not is_query:
        raise ControlError("forbidden", f"refusing to alter LibreCAL heater setpoint: {head}")
    return cleaned


def _parse_fw_tuple(fw: str) -> tuple[int, int, int]:
    m = re.match(r"^\s*(\d+)\.(\d+)\.(\d+)", fw or "")
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _stable_standard_id(serial: str, coeff_set: str, label: str) -> int:
    digest = hashlib.sha256(f"LibreCAL:{serial}:{coeff_set}:{label}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], "big") & 0x7FFF_FFFF_FFFF_FFFF
    return val or 1


def list_librecal_devices(sysfs_root: Path = SYSFS_USB) -> list[dict]:
    """Passively enumerate connected LibreCAL modules via sysfs without opening any device."""
    results: list[dict] = []
    if not sysfs_root.is_dir():
        return results
    valid_hex = {(f"{v:04x}", f"{p:04x}") for v, p in LIBRECAL_VID_PIDS}
    for entry in sorted(sysfs_root.iterdir()):
        vid_s = _read_sysfs(entry / "idVendor")
        pid_s = _read_sysfs(entry / "idProduct")
        if not vid_s or not pid_s:
            continue
        pair = (vid_s.lower(), pid_s.lower())
        if pair not in valid_hex:
            continue
        product = _read_sysfs(entry / "product") or ""
        manufacturer = _read_sysfs(entry / "manufacturer") or ""
        serial = _read_sysfs(entry / "serial") or ""
        if product and product != LIBRECAL_PRODUCT:
            continue
        busnum = _read_sysfs(entry / "busnum")
        devnum = _read_sysfs(entry / "devnum")
        devnode = (
            f"/dev/bus/usb/{int(busnum):03d}/{int(devnum):03d}"
            if busnum and devnum and busnum.isdigit() and devnum.isdigit()
            else None
        )
        usb_accessible = bool(devnode and os.access(devnode, os.R_OK | os.W_OK))

        tty_path: str | None = None
        for iface in sorted(entry.glob(f"{entry.name}:1.*")):
            tty_dir = iface / "tty"
            if tty_dir.is_dir():
                for child in sorted(tty_dir.iterdir()):
                    cand = f"/dev/{child.name}"
                    if os.path.exists(cand):
                        tty_path = cand
                        break
            if tty_path:
                break
        tty_accessible = bool(tty_path and os.access(tty_path, os.R_OK | os.W_OK))

        vendor_driver = None
        drv_link = entry / f"{entry.name}:1.{LIBRECAL_VENDOR_INTERFACE}" / "driver"
        if drv_link.is_symlink():
            try:
                vendor_driver = os.path.basename(os.readlink(drv_link))
            except OSError:
                vendor_driver = None

        results.append({
            "location": entry.name,
            "vid": int(vid_s, 16),
            "pid": int(pid_s, 16),
            "vid_pid": f"{vid_s.lower()}:{pid_s.lower()}",
            "manufacturer": manufacturer,
            "product": product or LIBRECAL_PRODUCT,
            "serial": serial,
            "tty": tty_path,
            "tty_accessible": tty_accessible,
            "devnode": devnode,
            "usb_accessible": usb_accessible,
            "vendor_driver": vendor_driver,
            "accessible": bool(tty_accessible or usb_accessible),
        })
    return results


# -- Transports -------------------------------------------------------------------------

class SerialSCPI:
    """Zero-dependency POSIX CDC-ACM line transport for LibreCAL (`/dev/ttyACM*`)."""

    name = "cdc_acm"

    def __init__(self, tty_path: str):
        self.tty_path = tty_path
        self._fd: int | None = None
        self._buf = bytearray()

    @property
    def is_open(self) -> bool:
        return self._fd is not None

    def open(self) -> None:
        if self._fd is not None:
            return
        try:
            fd = os.open(self.tty_path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError as exc:
            raise ControlError(
                "librecal_permission",
                f"no read/write access to LibreCAL {self.tty_path}; run: sudo librevnactl permissions install",
            ) from exc
        except OSError as exc:
            raise ControlError("librecal_error", f"cannot open LibreCAL {self.tty_path}: {exc}") from exc
        try:
            # Advisory exclusive lock so concurrent CLI/status checks never corrupt an active SCPI stream
            lock_deadline = time.monotonic() + 1.0
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= lock_deadline:
                        raise ControlError("librecal_busy", f"LibreCAL {self.tty_path} is busy with another operation") from exc
                    time.sleep(0.03)
            attrs = termios.tcgetattr(fd)
            tty.setraw(fd)
            attrs = termios.tcgetattr(fd)
            attrs[2] |= termios.CLOCAL | termios.CREAD
            attrs[2] &= ~termios.HUPCL
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            # Assert DTR & RTS so TinyUSB CDC host-ready gate enables TX
            bits = struct.pack("I", termios.TIOCM_DTR | termios.TIOCM_RTS)
            try:
                fcntl.ioctl(fd, termios.TIOCMBIS, bits)
            except OSError:
                pass
            termios.tcflush(fd, termios.TCIOFLUSH)
            # Drain any stale TX packets left in LibreCAL's TinyUSB CDC buffer from an interrupted read
            drain_end = time.monotonic() + 0.5
            while time.monotonic() < drain_end:
                rfds, _, _ = select.select([fd], [], [], 0.04)
                if not rfds:
                    break
                try:
                    stale = os.read(fd, 4096)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                if not stale:
                    break
        except Exception:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)
            raise
        self._fd = fd
        self._buf.clear()

    def close(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        self._buf.clear()

    def flush(self) -> None:
        self._buf.clear()
        if self._fd is not None:
            try:
                termios.tcflush(self._fd, termios.TCIFLUSH)
            except OSError:
                pass

    def send_line(self, line: str, timeout: float = 2.0) -> None:
        if self._fd is None:
            raise ControlError("librecal_error", "LibreCAL serial port is not open")
        payload = (line + "\r\n").encode("ascii")
        deadline = time.monotonic() + timeout
        view = memoryview(payload)
        sent = 0
        while sent < len(payload):
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise ControlError("librecal_timeout", f"timed out writing to LibreCAL {self.tty_path}")
            _, wfds, _ = select.select([], [self._fd], [], min(0.2, rem))
            if not wfds:
                continue
            try:
                n = os.write(self._fd, view[sent:])
            except BlockingIOError:
                continue
            except OSError as exc:
                raise ControlError("librecal_error", f"LibreCAL write failed: {exc}") from exc
            if n <= 0:
                raise ControlError("librecal_error", "LibreCAL write returned 0 bytes")
            sent += n

    def read_line(self, timeout: float = 2.0) -> str:
        if self._fd is None:
            raise ControlError("librecal_error", "LibreCAL serial port is not open")
        deadline = time.monotonic() + timeout
        zero_reads = 0
        while True:
            nl = self._buf.find(b"\n")
            if nl >= 0:
                raw = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                return raw.rstrip(b"\r").decode("ascii", "replace")
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise ControlError("librecal_timeout", "timed out waiting for LibreCAL response")
            rfds, _, _ = select.select([self._fd], [], [], min(0.2, rem))
            if not rfds:
                continue
            try:
                chunk = os.read(self._fd, 4096)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise ControlError("librecal_error", f"LibreCAL read failed: {exc}") from exc
            if not chunk:
                zero_reads += 1
                if not os.path.exists(self.tty_path) or zero_reads >= 5:
                    raise ControlError("librecal_error", "LibreCAL serial stream interrupted or disconnected")
                time.sleep(0.01)
                continue
            zero_reads = 0
            self._buf.extend(chunk)


class VendorBulkSCPI:
    """Direct libusb-1.0 bulk interface-2 transport (EP 0x03 OUT / 0x83 IN), matching LibreVNA-GUI."""

    name = "libusb_vendor"

    def __init__(self, *, location: str | None = None, serial: str | None = None):
        self.location = location
        self.serial = serial
        self._lib = None
        self._ctx = ctypes.c_void_p()
        self._handle = ctypes.c_void_p()
        self._claimed = False
        self._rx_buf = ctypes.create_string_buffer(8192)
        self._buf = bytearray()
        self.actual_location: str | None = None
        self.actual_serial: str | None = None

    @property
    def is_open(self) -> bool:
        return bool(self._handle)

    def open(self) -> None:
        if self._handle:
            return
        lib = self._lib = _load_libusb()
        rc = lib.libusb_init(ctypes.byref(self._ctx))
        if rc != LIBUSB_SUCCESS:
            raise _librecal_usb_error(rc, "libusb_init(LibreCAL)")
        devs = ctypes.POINTER(ctypes.c_void_p)()
        cnt = lib.libusb_get_device_list(self._ctx, ctypes.byref(devs))
        if cnt < 0:
            lib.libusb_exit(self._ctx)
            self._ctx = ctypes.c_void_p()
            raise _librecal_usb_error(int(cnt), "libusb_get_device_list(LibreCAL)")

        matched = None
        last_err = None
        try:
            for i in range(cnt):
                dev = devs[i]
                desc = _DeviceDescriptor()
                if lib.libusb_get_device_descriptor(dev, ctypes.byref(desc)) != 0:
                    continue
                if (desc.idVendor, desc.idProduct) not in LIBRECAL_VID_PIDS:
                    continue
                loc = _device_location(lib, dev)
                if self.location and loc != self.location:
                    continue
                handle = ctypes.c_void_p()
                rc = lib.libusb_open(dev, ctypes.byref(handle))
                if rc != LIBUSB_SUCCESS:
                    last_err = _librecal_usb_error(rc, f"libusb_open(LibreCAL {loc})")
                    continue
                sbuf = ctypes.create_string_buffer(128)
                prod = ""
                if desc.iProduct:
                    n = lib.libusb_get_string_descriptor_ascii(handle, desc.iProduct, sbuf, 128)
                    if n > 0:
                        prod = sbuf.value.decode("ascii", "replace")
                ser = ""
                if desc.iSerialNumber:
                    n = lib.libusb_get_string_descriptor_ascii(handle, desc.iSerialNumber, sbuf, 128)
                    if n > 0:
                        ser = sbuf.value.decode("ascii", "replace")
                if prod != LIBRECAL_PRODUCT:
                    lib.libusb_close(handle)
                    continue
                if self.serial and ser != self.serial:
                    lib.libusb_close(handle)
                    continue
                matched = handle
                self.actual_location = loc
                self.actual_serial = ser
                break
        finally:
            lib.libusb_free_device_list(devs, 1)

        if not matched:
            lib.libusb_exit(self._ctx)
            self._ctx = ctypes.c_void_p()
            if last_err is not None:
                raise last_err
            raise ControlError("not_found", f"LibreCAL ({self.serial or self.location or 'any'}) not found on USB")

        self._handle = matched
        rc = lib.libusb_claim_interface(self._handle, LIBRECAL_VENDOR_INTERFACE)
        if rc != LIBUSB_SUCCESS:
            self.close()
            raise _librecal_usb_error(rc, f"claim LibreCAL vendor interface {LIBRECAL_VENDOR_INTERFACE}")
        self._claimed = True
        self._buf.clear()

    def close(self) -> None:
        lib = self._lib
        if lib is None:
            return
        if self._handle:
            if self._claimed:
                try:
                    lib.libusb_release_interface(self._handle, LIBRECAL_VENDOR_INTERFACE)
                except Exception:
                    pass
                self._claimed = False
            try:
                lib.libusb_close(self._handle)
            except Exception:
                pass
            self._handle = ctypes.c_void_p()
        if self._ctx:
            try:
                lib.libusb_exit(self._ctx)
            except Exception:
                pass
            self._ctx = ctypes.c_void_p()
        self._buf.clear()

    def flush(self) -> None:
        self._buf.clear()
        if not self._handle:
            return
        transferred = ctypes.c_int(0)
        for _ in range(8):
            rc = self._lib.libusb_bulk_transfer(
                self._handle, LIBRECAL_EP_IN, self._rx_buf, len(self._rx_buf), ctypes.byref(transferred), 10
            )
            if rc != LIBUSB_SUCCESS or transferred.value <= 0:
                break

    def send_line(self, line: str, timeout: float = 2.0) -> None:
        if not self._handle:
            raise ControlError("librecal_error", "LibreCAL USB interface is not open")
        payload = (line + "\r\n").encode("ascii")
        transferred = ctypes.c_int(0)
        rc = self._lib.libusb_bulk_transfer(
            self._handle, LIBRECAL_EP_OUT, payload, len(payload), ctypes.byref(transferred), int(timeout * 1000)
        )
        if rc != LIBUSB_SUCCESS:
            raise _librecal_usb_error(rc, "LibreCAL USB bulk OUT")

    def read_line(self, timeout: float = 2.0) -> str:
        if not self._handle:
            raise ControlError("librecal_error", "LibreCAL USB interface is not open")
        deadline = time.monotonic() + timeout
        transferred = ctypes.c_int(0)
        while True:
            nl = self._buf.find(b"\n")
            if nl >= 0:
                raw = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                return raw.rstrip(b"\r").decode("ascii", "replace")
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise ControlError("librecal_timeout", "timed out waiting for LibreCAL USB response")
            wait_ms = max(20, min(250, int(rem * 1000)))
            rc = self._lib.libusb_bulk_transfer(
                self._handle, LIBRECAL_EP_IN, self._rx_buf, len(self._rx_buf), ctypes.byref(transferred), wait_ms
            )
            if rc == LIBUSB_SUCCESS and transferred.value > 0:
                self._buf.extend(self._rx_buf.raw[: transferred.value])
            elif rc == LIBUSB_ERROR_TIMEOUT:
                if transferred.value > 0:
                    self._buf.extend(self._rx_buf.raw[: transferred.value])
            else:
                raise _librecal_usb_error(rc, "LibreCAL USB bulk IN")


# -- Touchstone Parsing & Format-3 Calkit Construction ----------------------------------

@dataclass
class TouchstoneTable:
    ports: int
    filename: str
    datapoints: list[tuple[float, list[complex]]] = field(default_factory=list)

    @property
    def min_hz(self) -> float:
        return self.datapoints[0][0] if self.datapoints else 0.0

    @property
    def max_hz(self) -> float:
        return self.datapoints[-1][0] if self.datapoints else 0.0

    def to_format3_json(self) -> dict:
        return {
            "ports": self.ports,
            "filename": self.filename,
            "datapoints": [
                {
                    "frequency": float(freq),
                    "Sparams": [{"real": float(c.real), "imag": float(c.imag)} for c in sp],
                }
                for freq, sp in self.datapoints
            ],
        }


@dataclass
class CoefficientSet:
    name: str
    serial: str
    ports: tuple[int, ...]
    opens: dict[int, TouchstoneTable] = field(default_factory=dict)
    shorts: dict[int, TouchstoneTable] = field(default_factory=dict)
    loads: dict[int, TouchstoneTable] = field(default_factory=dict)
    throughs: dict[tuple[int, int], TouchstoneTable] = field(default_factory=dict)

    def min_hz(self) -> float:
        vals = [t.min_hz for t in self._all_tables() if t.datapoints]
        return max(vals) if vals else 0.0

    def max_hz(self) -> float:
        vals = [t.max_hz for t in self._all_tables() if t.datapoints]
        return min(vals) if vals else 0.0

    def _all_tables(self) -> list[TouchstoneTable]:
        return [*self.opens.values(), *self.shorts.values(), *self.loads.values(), *self.throughs.values()]


def parse_touchstone_lines(lines: list[str], ports: int, *, filename: str) -> TouchstoneTable:
    """Parse Touchstone `.s1p`/`.s2p` lines into LibreVNA internal `[S11, S12, S21, S22]` order."""
    freq_scale = 1e9  # LibreCAL stores Touchstone in GHz S RI R 50
    fmt = "RI"
    nums: list[float] = []
    for raw in lines:
        line = raw.split("!", 1)[0].strip()
        if not line:
            continue
        if line.startswith("#"):
            tokens = line[1:].split()
            skip_next = False
            for tok in tokens:
                if skip_next:
                    skip_next = False
                    continue
                up = tok.upper()
                if up == "HZ":
                    freq_scale = 1.0
                elif up == "KHZ":
                    freq_scale = 1e3
                elif up == "MHZ":
                    freq_scale = 1e6
                elif up == "GHZ":
                    freq_scale = 1e9
                elif up in ("RI", "MA", "DB"):
                    fmt = up
                elif up == "R":
                    skip_next = True
            continue
        for tok in line.replace(",", " ").split():
            nums.append(float(tok))

    row_len = 1 + 2 * ports * ports
    if not nums or len(nums) % row_len != 0:
        raise ControlError("librecal_error", f"invalid LibreCAL Touchstone table for {filename} ({len(nums)} values)")

    def _mk(a: float, b: float) -> complex:
        if fmt == "RI":
            return complex(a, b)
        mag = (10.0 ** (a / 20.0)) if fmt == "DB" else a
        return cmath.rect(mag, math.radians(b))

    pts: list[tuple[float, list[complex]]] = []
    for off in range(0, len(nums), row_len):
        freq_hz = nums[off] * freq_scale
        sp = [_mk(nums[off + 1 + 2 * k], nums[off + 2 + 2 * k]) for k in range(ports * ports)]
        # Touchstone 2-port order is S11, S21, S12, S22; LibreVNA internal order is [S11, S12, S21, S22]
        if ports == 2:
            sp[1], sp[2] = sp[2], sp[1]
        pts.append((freq_hz, sp))
    pts.sort(key=lambda item: item[0])
    return TouchstoneTable(ports=ports, filename=filename, datapoints=pts)


def build_librecal_calkit(
    coeffs: CoefficientSet,
    *,
    setup_name: str = "",
    port_map: dict[int, int] | None = None,
) -> tuple[dict, dict[tuple, int]]:
    """Build an exact LibreVNA format-3 calkit JSON dict + standard IDs from LibreCAL coefficients."""
    standards: list[dict] = []
    std_ids: dict[tuple, int] = {}

    for p in sorted(coeffs.ports):
        if p in coeffs.opens and coeffs.opens[p].datapoints:
            sid = _stable_standard_id(coeffs.serial, coeffs.name, f"P{p}_OPEN")
            std_ids[("Open", p)] = sid
            standards.append({
                "type": "Open",
                "params": {
                    "name": f"Port {p}",
                    "id": sid,
                    "Z0": 50.0,
                    "delay": 0.0,
                    "loss": 0.0,
                    "C0": 0.0, "C1": 0.0, "C2": 0.0, "C3": 0.0,
                    "touchstone": coeffs.opens[p].to_format3_json(),
                },
            })
        if p in coeffs.shorts and coeffs.shorts[p].datapoints:
            sid = _stable_standard_id(coeffs.serial, coeffs.name, f"P{p}_SHORT")
            std_ids[("Short", p)] = sid
            standards.append({
                "type": "Short",
                "params": {
                    "name": f"Port {p}",
                    "id": sid,
                    "Z0": 50.0,
                    "delay": 0.0,
                    "loss": 0.0,
                    "L0": 0.0, "L1": 0.0, "L2": 0.0, "L3": 0.0,
                    "touchstone": coeffs.shorts[p].to_format3_json(),
                },
            })
        if p in coeffs.loads and coeffs.loads[p].datapoints:
            sid = _stable_standard_id(coeffs.serial, coeffs.name, f"P{p}_LOAD")
            std_ids[("Load", p)] = sid
            standards.append({
                "type": "Load",
                "params": {
                    "name": f"Port {p}",
                    "id": sid,
                    "Z0": 50.0,
                    "delay": 0.0,
                    "loss": 0.0,
                    "resistance": 50.0,
                    "Cparallel": 0.0,
                    "Lseries": 0.0,
                    "Cfirst": True,
                    "touchstone": coeffs.loads[p].to_format3_json(),
                },
            })

    for (p1, p2), table in sorted(coeffs.throughs.items()):
        if not table.datapoints:
            continue
        sid = _stable_standard_id(coeffs.serial, coeffs.name, f"P{p1}{p2}_THROUGH")
        std_ids[("Through", p1, p2)] = sid
        standards.append({
            "type": "Through",
            "params": {
                "name": f"Port {p1} to {p2}",
                "id": sid,
                "Z0": 50.0,
                "delay": 0.0,
                "loss": 0.0,
                "touchstone": table.to_format3_json(),
            },
        })

    desc = "Automatically created from LibreCAL module"
    if port_map:
        pm = ", ".join(f"VNA P{vp}->Cal P{cp}" for vp, cp in sorted(port_map.items()))
        desc = f"LibreCAL ({coeffs.name}) [{pm}]"
    if setup_name.strip():
        desc = f"{setup_name.strip()} | {desc}"

    calkit = {
        "Manufacturer": f"LibreCAL ({coeffs.name})",
        "Serialnumber": coeffs.serial,
        "Description": desc,
        "version": "1.6.5-librevnactl",
        "standards": standards,
    }
    return calkit, std_ids


# -- LibreCAL High-Level Driver ---------------------------------------------------------

class LibreCAL:
    """High-level SCPI driver for a LibreCAL electronic calibration module."""

    def __init__(
        self,
        *,
        serial: str | None = None,
        location: str | None = None,
        timeout: float = 2.0,
        transport=None,
    ):
        self.requested_serial = serial
        self.requested_location = location
        self.timeout = timeout
        self._injected_transport = transport
        self._transport = None
        self._holds_io_lock = False
        self.serial: str = serial or ""
        self.firmware: str = ""
        self.location: str | None = location
        self.num_ports: int = 4

    @property
    def is_open(self) -> bool:
        return self._transport is not None and self._transport.is_open

    @property
    def transport_name(self) -> str:
        return getattr(self._transport, "name", "none")

    def __enter__(self) -> "LibreCAL":
        self.open()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def open(self) -> None:
        if self.is_open:
            return
        if self._injected_transport is not None:
            tr = self._injected_transport
            tr.open()
            self._transport = tr
        else:
            if not _LIBRECAL_IO_LOCK.acquire(timeout=1.5):
                raise ControlError("librecal_busy", "LibreCAL is currently busy with another calibration step")
            self._holds_io_lock = True
            try:
                devs = list_librecal_devices()
                if self.requested_serial:
                    devs = [d for d in devs if d.get("serial") == self.requested_serial]
                if self.requested_location:
                    devs = [d for d in devs if d.get("location") == self.requested_location]
                if not devs:
                    target = self.requested_serial or self.requested_location or "any"
                    raise ControlError("not_found", f"LibreCAL ({target}) not found on USB")
                dev = devs[0]
                self.location = dev["location"]
                if dev["tty"] and dev["tty_accessible"]:
                    tr = SerialSCPI(dev["tty"])
                    try:
                        tr.open()
                    except ControlError:
                        if dev["devnode"] and dev["usb_accessible"]:
                            tr = VendorBulkSCPI(location=dev["location"], serial=dev["serial"] or None)
                            tr.open()
                        else:
                            raise
                elif dev["devnode"] and dev["usb_accessible"]:
                    tr = VendorBulkSCPI(location=dev["location"], serial=dev["serial"] or None)
                    tr.open()
                else:
                    where = dev["tty"] or dev["devnode"] or dev["location"]
                    raise ControlError(
                        "librecal_permission",
                        f"LibreCAL detected at {where}, but no read/write access; "
                        "run: sudo librevnactl permissions install",
                    )
                self._transport = tr
            except Exception:
                self._release_io_lock()
                raise

        try:
            self._transport.flush()
            idn = self.query("*IDN?")
            parts = [p.strip() for p in idn.split(",")]
            if not parts or parts[0] != "LibreCAL":
                raise ControlError("librecal_error", f"unexpected *IDN? from LibreCAL: {idn!r}")
            if len(parts) >= 3 and parts[2]:
                self.serial = parts[2]
            if len(parts) >= 4 and parts[3]:
                self.firmware = parts[3]
            if not self.firmware:
                self.firmware = self.query(":FIRMWARE?")
            ports_s = self.query(":PORTS?")
            try:
                self.num_ports = max(1, int(ports_s))
            except ValueError:
                self.num_ports = 4
        except Exception:
            self.close()
            raise

    def _release_io_lock(self) -> None:
        if self._holds_io_lock:
            self._holds_io_lock = False
            try:
                _LIBRECAL_IO_LOCK.release()
            except RuntimeError:
                pass

    def close(self) -> None:
        try:
            if self._transport is not None:
                try:
                    self._transport.close()
                finally:
                    self._transport = None
        finally:
            self._release_io_lock()

    def command(self, cmd: str, *, timeout: float | None = None) -> None:
        safe = assert_safe_scpi(cmd)
        if not self.is_open:
            raise ControlError("librecal_error", "LibreCAL is not open")
        t = self.timeout if timeout is None else timeout
        self._transport.flush()
        self._transport.send_line(safe, timeout=t)
        resp = self._transport.read_line(timeout=t).strip()
        if resp.upper().startswith("ERROR"):
            raise ControlError("librecal_error", f"LibreCAL returned {resp!r} for {safe!r}")
        if resp != "":
            raise ControlError("librecal_error", f"unexpected response {resp!r} for LibreCAL command {safe!r}")

    def query(self, cmd: str, *, timeout: float | None = None) -> str:
        safe = assert_safe_scpi(cmd)
        if not self.is_open:
            raise ControlError("librecal_error", "LibreCAL is not open")
        t = self.timeout if timeout is None else timeout
        self._transport.flush()
        self._transport.send_line(safe, timeout=t)
        resp = self._transport.read_line(timeout=t).strip()
        if resp.upper().startswith("ERROR"):
            raise ControlError("librecal_error", f"LibreCAL returned {resp!r} for {safe!r}")
        return resp

    def query_block(self, cmd: str, *, timeout: float = 5.0, max_lines: int = 20_000) -> list[str]:
        safe = assert_safe_scpi(cmd)
        if not self.is_open:
            raise ControlError("librecal_error", "LibreCAL is not open")
        self._transport.flush()
        self._transport.send_line(safe, timeout=timeout)
        lines: list[str] = []
        started = False
        for _ in range(max_lines):
            line = self._transport.read_line(timeout=timeout).strip()
            if line.upper().startswith("ERROR"):
                raise ControlError("librecal_error", f"LibreCAL returned {line!r} for {safe!r}")
            if not started:
                if line == "START":
                    started = True
                continue
            if line == "END":
                return lines
            lines.append(line)
        raise ControlError("librecal_error", f"LibreCAL block response exceeded {max_lines} lines for {safe!r}")

    # -- Telemetry & Switching ----------------------------------------------------------

    def temperature(self) -> float:
        return float(self.query(":TEMP?"))

    def stabilized(self) -> bool:
        return self.query(":TEMP:STABLE?").upper() == "TRUE"

    def heater_power(self) -> float:
        return float(self.query(":HEAT:POW?"))

    def list_coeff_sets(self) -> list[str]:
        resp = self.query(":COEFF:LIST?")
        return [item.strip() for item in resp.split(",") if item.strip()]

    def get_port(self, port: int) -> str:
        if not 1 <= port <= self.num_ports:
            raise ControlError("invalid_argument", f"LibreCAL port must be in 1..{self.num_ports}")
        return self.query(f":PORT? {int(port)}")

    def set_port(self, port: int, standard: str, dest: int | None = None) -> None:
        if not 1 <= port <= self.num_ports:
            raise ControlError("invalid_argument", f"LibreCAL port must be in 1..{self.num_ports}")
        std = standard.strip().upper()
        if std == "THRU":
            std = "THROUGH"
        if std not in STANDARDS:
            raise ControlError("invalid_argument", f"standard must be one of {', '.join(STANDARDS)}")
        if std == "THROUGH":
            if dest is None or not 1 <= dest <= self.num_ports or dest == port:
                raise ControlError("invalid_argument", f"THROUGH requires distinct destination port in 1..{self.num_ports}")
            self.command(f":PORT {int(port)} THROUGH {int(dest)}")
        else:
            self.command(f":PORT {int(port)} {std}")

    def reset_ports(self) -> None:
        for p in range(1, self.num_ports + 1):
            self.command(f":PORT {p} NONE")

    def port_states(self) -> dict[str, str]:
        return {str(p): self.get_port(p) for p in range(1, self.num_ports + 1)}

    def check_factory_thru_delay(self) -> bool:
        """Read-only check from upstream caldevice.cpp for early units with factory THRU delay erratum."""
        if self.serial not in FACTORY_PROBLEM_SERIALS:
            return False
        try:
            for point_num, freq_ghz in ((451, 1.0), (551, 2.0), (651, 3.0)):
                ret = self.query(f":COEFF:GET? FACTORY P12_THROUGH {point_num}")
                parts = [p.strip() for p in ret.split(",")]
                if len(parts) == 9 and abs(float(parts[0]) - freq_ghz) < 1e-6:
                    s12 = complex(float(parts[3]), float(parts[4]))
                    expected_delay = 498e-12
                    expected_phase = expected_delay * (freq_ghz * 1e9) * 2.0 * math.pi
                    phase = -cmath.phase(s12)
                    while phase < expected_phase - math.pi:
                        phase += 2.0 * math.pi
                    delay = phase / (2.0 * math.pi) / (freq_ghz * 1e9)
                    if abs(delay - expected_delay) > 17e-12:
                        return True
        except Exception:
            return False
        return False

    def status(self) -> dict:
        temp_c = self.temperature()
        stable = self.stabilized()
        heater_w = self.heater_power()
        sets = self.list_coeff_sets()
        ports = self.port_states()
        return {
            "connected": True,
            "serial": self.serial,
            "firmware": self.firmware,
            "location": self.location,
            "transport": self.transport_name,
            "num_ports": self.num_ports,
            "temperature_c": round(temp_c, 2),
            "stabilized": stable,
            "heater_power_w": round(heater_w, 3),
            "coeff_sets": sets,
            "port_states": ports,
            "factory_delay_warning": self.serial in FACTORY_PROBLEM_SERIALS,
        }

    # -- Coefficient Download -----------------------------------------------------------

    def _download_table_fast(self, coeff_set: str, param_name: str, n_ports: int) -> TouchstoneTable:
        lines = self.query_block(f":COEFF:GET? {coeff_set} {param_name}", timeout=8.0)
        return parse_touchstone_lines(lines, n_ports, filename=f"LibreCAL/{param_name}")

    def _download_table_slow(self, coeff_set: str, param_name: str, n_ports: int) -> TouchstoneTable:
        count = int(self.query(f":COEFF:NUM? {coeff_set} {param_name}"))
        pts: list[tuple[float, list[complex]]] = []
        for idx in range(count):
            row = self.query(f":COEFF:GET? {coeff_set} {param_name} {idx}")
            vals = [float(x) for x in row.split(",")]
            freq_hz = vals[0] * 1e9
            sp = [complex(vals[1 + 2 * k], vals[2 + 2 * k]) for k in range((len(vals) - 1) // 2)]
            if len(sp) == 4:
                sp[1], sp[2] = sp[2], sp[1]
            pts.append((freq_hz, sp))
        pts.sort(key=lambda item: item[0])
        return TouchstoneTable(ports=n_ports, filename=f"LibreCAL/{param_name}", datapoints=pts)

    def load_coefficients(
        self,
        coeff_set: str = "FACTORY",
        ports: list[int] | tuple[int, ...] = (1, 2),
        *,
        use_cache: bool = True,
        on_progress=None,
    ) -> CoefficientSet:
        sorted_ports = tuple(sorted(set(int(p) for p in ports)))
        if not sorted_ports or any(not 1 <= p <= self.num_ports for p in sorted_ports):
            raise ControlError("invalid_argument", f"LibreCAL ports must be non-empty subset of 1..{self.num_ports}")

        cache_key = (self.serial, coeff_set, sorted_ports)
        if use_cache and self.serial:
            with _COEFF_CACHE_LOCK:
                cached = _COEFF_CACHE.get(cache_key)
                if cached is not None:
                    if on_progress:
                        on_progress(1, 1, "cached")
                    return cached

        avail_sets = self.list_coeff_sets()
        if coeff_set not in avail_sets:
            raise ControlError(
                "not_found",
                f"coefficient set {coeff_set!r} not found on LibreCAL (available: {', '.join(avail_sets)})",
            )

        fast_ok = _parse_fw_tuple(self.firmware) >= (0, 2, 1)

        tasks: list[tuple[str, str, int, tuple]] = []
        for p in sorted_ports:
            tasks.append(("open", f"P{p}_OPEN", 1, (p,)))
            tasks.append(("short", f"P{p}_SHORT", 1, (p,)))
            tasks.append(("load", f"P{p}_LOAD", 1, (p,)))
        for idx, p1 in enumerate(sorted_ports):
            for p2 in sorted_ports[idx + 1 :]:
                tasks.append(("through", f"P{p1}{p2}_THROUGH", 2, (p1, p2)))

        result = CoefficientSet(name=coeff_set, serial=self.serial, ports=sorted_ports)
        total = len(tasks)
        for step_idx, (kind, param_name, n_ports, key) in enumerate(tasks, start=1):
            if on_progress:
                on_progress(step_idx - 1, total, param_name)
            if fast_ok:
                table = self._download_table_fast(coeff_set, param_name, n_ports)
            else:
                table = self._download_table_slow(coeff_set, param_name, n_ports)
            if not table.datapoints:
                raise ControlError("incomplete", f"LibreCAL coefficient {coeff_set}/{param_name} is empty")
            if kind == "open":
                result.opens[key[0]] = table
            elif kind == "short":
                result.shorts[key[0]] = table
            elif kind == "load":
                result.loads[key[0]] = table
            else:
                result.throughs[(key[0], key[1])] = table
            if on_progress:
                on_progress(step_idx, total, param_name)

        if use_cache and self.serial:
            with _COEFF_CACHE_LOCK:
                _COEFF_CACHE[cache_key] = result
        return result


def clear_coefficient_cache() -> None:
    with _COEFF_CACHE_LOCK:
        _COEFF_CACHE.clear()


def probe_librecal_status(
    *,
    serial: str | None = None,
    factory=LibreCAL,
    list_devices_fn=list_librecal_devices,
) -> dict:
    """Safely discover and query LibreCAL status without raising if absent or permission-blocked."""
    global _LAST_STATUS
    is_hw = factory is LibreCAL
    devices = list_devices_fn() if is_hw else []
    if is_hw:
        matching = [d for d in devices if not serial or d.get("serial") == serial]
        if not matching:
            return {
                "connected": False,
                "detected": False,
                "devices": devices,
                "error": None,
            }
        dev = matching[0]
        if not dev["accessible"]:
            where = dev["tty"] or dev["devnode"] or dev["location"]
            return {
                "connected": False,
                "detected": True,
                "serial": dev["serial"],
                "location": dev["location"],
                "tty": dev["tty"],
                "devnode": dev["devnode"],
                "devices": devices,
                "error": {
                    "code": "permission",
                    "message": f"LibreCAL detected at {where}, no r/w access — run: sudo librevnactl permissions install",
                },
            }

    if is_hw and _LIBRECAL_IO_LOCK.locked():
        with _LAST_STATUS_LOCK:
            cached = dict(_LAST_STATUS) if _LAST_STATUS else None
        if cached is not None:
            cached["busy"] = True
            cached["devices"] = devices
            return cached
        dev = matching[0]
        return {
            "connected": True,
            "detected": True,
            "busy": True,
            "serial": dev["serial"],
            "location": dev["location"],
            "devices": devices,
            "error": None,
        }

    try:
        with factory(serial=serial) as caldev:
            st = caldev.status()
            st["detected"] = True
            st["busy"] = False
            st["devices"] = devices
            st["error"] = None
            if is_hw:
                with _LAST_STATUS_LOCK:
                    _LAST_STATUS = dict(st)
            return st
    except Exception as exc:
        err_code = exc.code if isinstance(exc, ControlError) else "librecal_error"
        return {
            "connected": False,
            "detected": bool(devices),
            "devices": devices,
            "error": {"code": err_code, "message": str(exc)},
        }
