"""Passive sysfs LibreVNA discovery + direct ctypes libusb-1.0 bulk transport."""
from __future__ import annotations

import ctypes
import ctypes.util
import os
from pathlib import Path
import threading

from .errors import ControlError
from .protocol import EP_DATA_IN, EP_DATA_OUT, EP_LOG_IN, PRODUCT_NAME, VID_PIDS

SYSFS_USB = Path("/sys/bus/usb/devices")

# libusb_error codes
LIBUSB_SUCCESS = 0
LIBUSB_ERROR_IO = -1
LIBUSB_ERROR_INVALID_PARAM = -2
LIBUSB_ERROR_ACCESS = -3
LIBUSB_ERROR_NO_DEVICE = -4
LIBUSB_ERROR_NOT_FOUND = -5
LIBUSB_ERROR_BUSY = -6
LIBUSB_ERROR_TIMEOUT = -7
LIBUSB_ERROR_OVERFLOW = -8
LIBUSB_ERROR_PIPE = -9
LIBUSB_ERROR_INTERRUPTED = -10
LIBUSB_ERROR_NO_MEM = -11
LIBUSB_ERROR_NOT_SUPPORTED = -12


class _DeviceDescriptor(ctypes.Structure):
    _fields_ = [
        ("bLength", ctypes.c_uint8),
        ("bDescriptorType", ctypes.c_uint8),
        ("bcdUSB", ctypes.c_uint16),
        ("bDeviceClass", ctypes.c_uint8),
        ("bDeviceSubClass", ctypes.c_uint8),
        ("bDeviceProtocol", ctypes.c_uint8),
        ("bMaxPacketSize0", ctypes.c_uint8),
        ("idVendor", ctypes.c_uint16),
        ("idProduct", ctypes.c_uint16),
        ("bcdDevice", ctypes.c_uint16),
        ("iManufacturer", ctypes.c_uint8),
        ("iProduct", ctypes.c_uint8),
        ("iSerialNumber", ctypes.c_uint8),
        ("bNumConfigurations", ctypes.c_uint8),
    ]


_LIBUSB_LOCK = threading.Lock()
_LIBUSB = None


def _load_libusb():
    global _LIBUSB
    if _LIBUSB is not None:
        return _LIBUSB
    with _LIBUSB_LOCK:
        if _LIBUSB is not None:
            return _LIBUSB
        candidates = ["libusb-1.0.so.0", "libusb-1.0.so"]
        found = ctypes.util.find_library("usb-1.0")
        if found:
            candidates.insert(0, found)
        lib = None
        last_err = None
        for name in candidates:
            try:
                lib = ctypes.CDLL(name)
                break
            except OSError as exc:
                last_err = exc
        if lib is None:
            raise ControlError("missing_dependency", f"libusb-1.0 shared library not found: {last_err}")

        lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        lib.libusb_init.restype = ctypes.c_int
        lib.libusb_exit.argtypes = [ctypes.c_void_p]
        lib.libusb_exit.restype = None
        lib.libusb_get_device_list.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))]
        lib.libusb_get_device_list.restype = ctypes.c_ssize_t
        lib.libusb_free_device_list.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_int]
        lib.libusb_free_device_list.restype = None
        lib.libusb_get_device_descriptor.argtypes = [ctypes.c_void_p, ctypes.POINTER(_DeviceDescriptor)]
        lib.libusb_get_device_descriptor.restype = ctypes.c_int
        lib.libusb_get_bus_number.argtypes = [ctypes.c_void_p]
        lib.libusb_get_bus_number.restype = ctypes.c_uint8
        lib.libusb_get_port_numbers.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int]
        lib.libusb_get_port_numbers.restype = ctypes.c_int
        lib.libusb_open.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.libusb_open.restype = ctypes.c_int
        lib.libusb_close.argtypes = [ctypes.c_void_p]
        lib.libusb_close.restype = None
        lib.libusb_claim_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_claim_interface.restype = ctypes.c_int
        lib.libusb_release_interface.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_release_interface.restype = ctypes.c_int
        lib.libusb_get_string_descriptor_ascii.argtypes = [
            ctypes.c_void_p, ctypes.c_uint8, ctypes.c_char_p, ctypes.c_int
        ]
        lib.libusb_get_string_descriptor_ascii.restype = ctypes.c_int
        lib.libusb_bulk_transfer.argtypes = [
            ctypes.c_void_p, ctypes.c_uint8, ctypes.c_char_p, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.c_uint,
        ]
        lib.libusb_bulk_transfer.restype = ctypes.c_int
        lib.libusb_clear_halt.argtypes = [ctypes.c_void_p, ctypes.c_uint8]
        lib.libusb_clear_halt.restype = ctypes.c_int
        lib.libusb_strerror.argtypes = [ctypes.c_int]
        lib.libusb_strerror.restype = ctypes.c_char_p

        _LIBUSB = lib
        return lib


def _usb_error(rc: int, action: str) -> ControlError:
    lib = _load_libusb()
    desc = lib.libusb_strerror(rc).decode("utf-8", "replace") if rc < 0 else f"rc={rc}"
    if rc == LIBUSB_ERROR_ACCESS:
        return ControlError("permission", f"{action}: {desc}; run: sudo librevnactl permissions install")
    if rc == LIBUSB_ERROR_BUSY:
        return ControlError(
            "busy",
            f"{action}: USB interface is claimed by another process (e.g. LibreVNA-GUI); disconnect it first",
        )
    if rc == LIBUSB_ERROR_NO_DEVICE:
        return ControlError("disconnected", f"{action}: USB device disconnected")
    if rc == LIBUSB_ERROR_TIMEOUT:
        return ControlError("timeout", f"{action}: USB transfer timed out")
    return ControlError("device_error", f"{action}: {desc} ({rc})")


def _read_sysfs(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def list_devices(sysfs_root: Path = SYSFS_USB) -> list[dict]:
    """Passively enumerate LibreVNA USB devices via sysfs without opening or claiming interfaces."""
    results: list[dict] = []
    if not sysfs_root.is_dir():
        return results
    valid_hex = {(f"{v:04x}", f"{p:04x}") for v, p in VID_PIDS}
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
        busnum = _read_sysfs(entry / "busnum")
        devnum = _read_sysfs(entry / "devnum")
        devnode = (
            f"/dev/bus/usb/{int(busnum):03d}/{int(devnum):03d}"
            if busnum and devnum and busnum.isdigit() and devnum.isdigit()
            else None
        )
        accessible = bool(devnode and os.access(devnode, os.R_OK | os.W_OK))
        # Check if interface 0 is bound to usbfs (claimed by another userspace process like LibreVNA-GUI)
        driver_link = entry / f"{entry.name}:1.0" / "driver"
        claimed_by = None
        if driver_link.is_symlink():
            try:
                claimed_by = os.path.basename(os.readlink(driver_link))
            except OSError:
                claimed_by = None
        candidate = product == PRODUCT_NAME or (not product and pair == ("1209", "4121"))
        results.append({
            "location": entry.name,
            "vid": int(vid_s, 16),
            "pid": int(pid_s, 16),
            "vid_pid": f"{vid_s.lower()}:{pid_s.lower()}",
            "manufacturer": manufacturer,
            "product": product,
            "serial": serial,
            "devnode": devnode,
            "accessible": accessible,
            "claimed_driver": claimed_by,
            "candidate": candidate,
        })
    return results


def _device_location(lib, dev) -> str:
    bus = lib.libusb_get_bus_number(dev)
    ports_arr = (ctypes.c_uint8 * 8)()
    n = lib.libusb_get_port_numbers(dev, ports_arr, 8)
    if n <= 0:
        return f"{bus}-0"
    return f"{bus}-" + ".".join(str(ports_arr[i]) for i in range(n))


class USBTransport:
    """Direct libusb-1.0 bulk endpoint transport for one LibreVNA unit."""

    def __init__(self, *, location: str | None = None, serial: str | None = None):
        self.location = location
        self.serial = serial
        self._lib = None
        self._ctx = ctypes.c_void_p()
        self._handle = ctypes.c_void_p()
        self._claimed = False
        self._rx_buf = ctypes.create_string_buffer(8192)
        self._log_buf = ctypes.create_string_buffer(2048)
        self.actual_location: str | None = None
        self.actual_serial: str | None = None
        self.vid: int = 0x1209
        self.pid: int = 0x4121

    @property
    def is_open(self) -> bool:
        return bool(self._handle)

    def open(self) -> None:
        lib = self._lib = _load_libusb()
        rc = lib.libusb_init(ctypes.byref(self._ctx))
        if rc != LIBUSB_SUCCESS:
            raise _usb_error(rc, "libusb_init")

        devs = ctypes.POINTER(ctypes.c_void_p)()
        cnt = lib.libusb_get_device_list(self._ctx, ctypes.byref(devs))
        if cnt < 0:
            lib.libusb_exit(self._ctx)
            self._ctx = ctypes.c_void_p()
            raise _usb_error(int(cnt), "libusb_get_device_list")

        matched_handle = None
        last_open_err = None
        try:
            for i in range(cnt):
                dev = devs[i]
                desc = _DeviceDescriptor()
                if lib.libusb_get_device_descriptor(dev, ctypes.byref(desc)) != 0:
                    continue
                if (desc.idVendor, desc.idProduct) not in VID_PIDS:
                    continue
                loc = _device_location(lib, dev)
                if self.location and loc != self.location:
                    continue
                handle = ctypes.c_void_p()
                rc = lib.libusb_open(dev, ctypes.byref(handle))
                if rc != LIBUSB_SUCCESS:
                    last_open_err = _usb_error(rc, f"libusb_open({loc})")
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
                if prod != PRODUCT_NAME:
                    lib.libusb_close(handle)
                    continue
                if self.serial and ser != self.serial:
                    lib.libusb_close(handle)
                    continue
                matched_handle = handle
                self.actual_location = loc
                self.actual_serial = ser
                self.vid = desc.idVendor
                self.pid = desc.idProduct
                break
        finally:
            lib.libusb_free_device_list(devs, 1)

        if not matched_handle:
            lib.libusb_exit(self._ctx)
            self._ctx = ctypes.c_void_p()
            if last_open_err is not None:
                raise last_open_err
            target = self.serial or self.location or "any"
            raise ControlError("not_found", f"LibreVNA ({target}) not found on USB")

        self._handle = matched_handle
        rc = lib.libusb_claim_interface(self._handle, 0)
        if rc != LIBUSB_SUCCESS:
            self.close()
            raise _usb_error(rc, f"claim interface 0 on USB {self.actual_location}")
        self._claimed = True

    def close(self) -> None:
        lib = self._lib
        if lib is None:
            return
        if self._handle:
            if self._claimed:
                try:
                    lib.libusb_release_interface(self._handle, 0)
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

    def write(self, data: bytes, timeout_ms: int = 500) -> int:
        if not self._handle:
            raise ControlError("disconnected", "USB device is not open")
        transferred = ctypes.c_int(0)
        rc = self._lib.libusb_bulk_transfer(
            self._handle, EP_DATA_OUT, data, len(data), ctypes.byref(transferred), int(timeout_ms)
        )
        if rc != LIBUSB_SUCCESS:
            raise _usb_error(rc, "USB bulk OUT")
        return transferred.value

    def read_data(self, timeout_ms: int = 50) -> bytes:
        if not self._handle:
            raise ControlError("disconnected", "USB device is not open")
        transferred = ctypes.c_int(0)
        rc = self._lib.libusb_bulk_transfer(
            self._handle, EP_DATA_IN, self._rx_buf, len(self._rx_buf), ctypes.byref(transferred), int(timeout_ms)
        )
        if rc == LIBUSB_SUCCESS:
            return self._rx_buf.raw[: transferred.value]
        if rc == LIBUSB_ERROR_TIMEOUT:
            if transferred.value > 0:
                return self._rx_buf.raw[: transferred.value]
            return b""
        raise _usb_error(rc, "USB bulk IN")

    def read_log(self, timeout_ms: int = 10) -> bytes:
        if not self._handle:
            return b""
        transferred = ctypes.c_int(0)
        rc = self._lib.libusb_bulk_transfer(
            self._handle, EP_LOG_IN, self._log_buf, len(self._log_buf), ctypes.byref(transferred), int(timeout_ms)
        )
        if rc in (LIBUSB_SUCCESS, LIBUSB_ERROR_TIMEOUT) and transferred.value > 0:
            return self._log_buf.raw[: transferred.value]
        return b""
