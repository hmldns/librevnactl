"""Packaged, explicit Linux udev device-access setup for LibreVNA USB devices."""
from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
import os
from pathlib import Path
import pwd
import shlex
import shutil
import subprocess
import sys
import tempfile

from .errors import ControlError
from .librecal import list_librecal_devices
from .usb import list_devices

RULES_DIRECTORY = Path("/etc/udev/rules.d")
SETFACL = Path("/usr/bin/setfacl")


@dataclass(frozen=True)
class AccessRule:
    username: str
    uid: int
    text: str

    @property
    def filename(self) -> str:
        return f"70-librevnactl-u{self.uid}.rules"


def prepare_rule(*, username: str | None = None) -> AccessRule:
    if sys.platform != "linux":
        raise ControlError("unsupported", "udev permissions setup is supported on Linux")
    if username is None:
        username = os.environ.get("SUDO_USER") if os.geteuid() == 0 else pwd.getpwuid(os.getuid()).pw_name
    if not username:
        raise ControlError("invalid_argument", "specify --user with the regular Linux account that runs librevnactl")
    try:
        account = pwd.getpwnam(username)
    except KeyError as exc:
        raise ControlError("invalid_argument", f"unknown Linux user: {username}") from exc
    if account.pw_uid == 0:
        raise ControlError("invalid_argument", "choose a regular user; root already has device access")
    template = files("librevnactl").joinpath("data/70-librevnactl.rules.in").read_text(encoding="utf-8")
    return AccessRule(account.pw_name, account.pw_uid, template.replace("@UID@", str(account.pw_uid)))


def _run(arguments: list[str]) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ControlError("udev", f"{arguments[0]} failed: {exc}") from exc
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
        raise ControlError("udev", f"{shlex.join(arguments)}: {detail}")
    return result


def _existing_rule_matches(destination: Path, text: str) -> bool:
    if destination.is_symlink():
        raise ControlError("conflict", f"refusing to replace a symlink: {destination}")
    if not destination.exists():
        return False
    if not destination.is_file() or destination.read_text(encoding="utf-8") != text:
        raise ControlError("conflict", f"refusing to overwrite a different existing rule: {destination}")
    return True


def _install_file(rule: AccessRule, destination: Path) -> None:
    if _existing_rule_matches(destination, rule.text):
        return
    destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                     prefix=".librevnactl-", suffix=".tmp") as staged:
        staged.write(rule.text)
        staged.flush()
        os.fchmod(staged.fileno(), 0o644)
        try:
            os.link(staged.name, destination)
        except FileExistsError:
            _existing_rule_matches(destination, rule.text)


def install_rule(rule: AccessRule) -> dict:
    if os.geteuid() != 0:
        command = shlex.join(["sudo", sys.executable, "-B", "-m", "librevnactl", "permissions", "install",
                              "--user", rule.username])
        raise ControlError("permission", f"installing a udev rule requires administrator privileges; run: {command}")
    if not os.access(SETFACL, os.X_OK):
        raise ControlError("missing_dependency", "install the acl package first; /usr/bin/setfacl is required")
    udevadm = shutil.which("udevadm")
    if udevadm is None:
        raise ControlError("missing_dependency", "udevadm is required for permissions setup")
    destination = RULES_DIRECTORY / rule.filename
    _existing_rule_matches(destination, rule.text)
    version = _run([udevadm, "--version"]).stdout.strip().split()[0]
    if int(version) >= 254:
        with tempfile.TemporaryDirectory(prefix="librevnactl-rule-") as directory:
            staged = Path(directory) / rule.filename
            staged.write_text(rule.text, encoding="utf-8")
            _run([udevadm, "verify", str(staged)])
    _install_file(rule, destination)
    applied_to = []
    try:
        _run([udevadm, "control", "--reload-rules"])
        nodes: list[str] = [
            dev["devnode"]
            for dev in list_devices()
            if dev["candidate"] and dev.get("devnode")
        ]
        for caldev in list_librecal_devices():
            for node in (caldev.get("devnode"), caldev.get("tty")):
                if node and node not in nodes:
                    nodes.append(node)
        for node in nodes:
            syspath = _run([udevadm, "info", "--query=path", f"--name={node}"]).stdout.strip()
            if not syspath.startswith("/devices/") or "\n" in syspath or ".." in syspath.split("/"):
                raise ControlError("udev", f"unexpected sysfs device path: {syspath!r}")
            _run([udevadm, "trigger", "--action=change", "--settle", f"/sys{syspath}"])
            applied_to.append(node)
    except ControlError as exc:
        raise ControlError(exc.code, f"rule installed at {destination}, but activation failed: {exc}") from exc
    return {"rule_file": str(destination), "user": rule.username, "uid": rule.uid, "applied_to": applied_to}
