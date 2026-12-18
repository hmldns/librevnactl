"""LibreVNA USB identity (serial + physical USB location) and passive sysfs presence."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import os
from pathlib import Path
import re

from .errors import ControlError
from .usb import SYSFS_USB, list_devices

LOCATION_RE = re.compile(r"[1-9][0-9]*-[1-9][0-9]*(?:\.[1-9][0-9]*)*")


def validate_location(location: str) -> str:
    if not isinstance(location, str) or not LOCATION_RE.fullmatch(location):
        raise ControlError("invalid_argument", f"device must be a physical USB location such as 1-8, not {location!r}")
    return location


@dataclass(frozen=True)
class Identity:
    location: str | None = None
    serial: str | None = None
    vid: int = 0x1209
    pid: int = 0x4121
    product: str | None = "VNA"
    devnode: str | None = None
    pin_location: bool = False

    @property
    def key(self) -> str:
        # Prefer stable STM32 hardware serial when known; fall back to physical USB port
        if self.serial:
            token = f"serial:{self.serial}"
        elif self.location:
            token = f"usb:{self.location}"
        else:
            token = "demo"
        return hashlib.sha256(token.encode()).hexdigest()[:24]

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_device(cls, item: dict) -> "Identity":
        return cls(
            location=item.get("location"),
            serial=item.get("serial") or None,
            vid=item.get("vid") or 0x1209,
            pid=item.get("pid") or 0x4121,
            product=item.get("product"),
            devnode=item.get("devnode"),
        )

    def resolve(self) -> "Identity":
        devices = [d for d in list_devices() if d["candidate"]]
        matches = devices
        if self.serial:
            matches = [d for d in matches if d.get("serial") == self.serial]
        if self.location and (self.pin_location or not self.serial):
            matches = [d for d in matches if d.get("location") == self.location]
        if not matches:
            target = self.serial or self.location or "any"
            raise ControlError("not_found", f"no LibreVNA found matching {target}")
        if len(matches) > 1:
            raise ControlError("ambiguous", "multiple LibreVNA devices matched; specify --serial or --device")
        return replace(
            self,
            location=matches[0]["location"],
            serial=matches[0].get("serial") or self.serial,
            vid=matches[0]["vid"],
            pid=matches[0]["pid"],
            product=matches[0].get("product"),
            devnode=matches[0].get("devnode"),
        )


def presence(identity: Identity, sysfs_root: Path = SYSFS_USB) -> tuple[str, tuple]:
    """Passive sysfs check without touching USB: 'absent', 'no_access', 'busy', or 'ready'."""
    devices = [d for d in list_devices(sysfs_root) if d["candidate"]]
    matched = None
    for d in devices:
        if identity.serial and d.get("serial") != identity.serial:
            continue
        if identity.location and (identity.pin_location or not identity.serial) and d.get("location") != identity.location:
            continue
        matched = d
        break
    if matched is None:
        return "absent", ()
    devnode = matched.get("devnode")
    loc = matched.get("location")
    try:
        st = os.stat(devnode or "")
        ino = st.st_ino
    except OSError:
        return "absent", (loc,)
    claimed = matched.get("claimed_driver")
    token = (loc, devnode, ino, claimed, matched.get("accessible"))
    if not matched.get("accessible"):
        return "no_access", token
    if claimed == "usbfs":
        return "busy", token
    return "ready", token


def select_identity(
    *,
    location: str | None = None,
    serial: str | None = None,
    known: list[Identity] = (),
) -> Identity:
    serial = serial or os.environ.get("LIBREVNA_SERIAL")
    location = location or os.environ.get("LIBREVNA_DEVICE")
    if location:
        validate_location(location)

    candidates: dict[str, Identity] = {i.key: i for i in known}
    for d in list_devices():
        if d["candidate"]:
            ident = Identity.from_device(d)
            candidates[ident.key] = ident

    filtered = list(candidates.values())
    if serial:
        filtered = [i for i in filtered if i.serial == serial]
    if location:
        filtered = [i for i in filtered if i.location == location]

    if not filtered:
        if serial or location:
            # Explicit selection lets a daemon wait for plug-in
            return Identity(location=location, serial=serial, pin_location=bool(location))
        raise ControlError(
            "not_found",
            "no LibreVNA found on USB; connect it, run `librevnactl devices`, or use --demo",
        )
    if len(filtered) > 1:
        raise ControlError("ambiguous", "multiple LibreVNA devices found; select one with --serial or --device")
    chosen = filtered[0]
    return replace(chosen, pin_location=True) if location else replace(chosen, pin_location=False)


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    path = Path(base) / "librevnactl" if base else Path(f"/tmp/librevnactl-{os.getuid()}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if path.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ControlError("permission", f"runtime directory must be owned by you with mode 0700: {path}")
    return path
