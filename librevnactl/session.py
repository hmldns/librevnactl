"""Persistent last-used session settings (sweep, calibration, de-embedding, TUI display).

Stored atomically in `$XDG_STATE_HOME/librevnactl/session.json` (plus `last.cal` when an
interactive calibration has not been saved to a named path yet). Never touched in `--demo` mode.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading

from .protocol import utc_now


def default_state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "librevnactl"


def default_session_path() -> Path:
    return default_state_dir() / "session.json"


class SessionStore:
    """Thread-safe, atomic JSON persistence for last-used VNA and TUI settings."""

    def __init__(self, path: Path | None = None, *, enabled: bool = True):
        self.path = path or default_session_path()
        self.enabled = enabled
        self._lock = threading.Lock()

    @property
    def auto_cal_path(self) -> Path:
        return self.path.parent / "last.cal"

    def load(self) -> dict:
        if not self.enabled or not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_sections(self, **sections) -> None:
        if not self.enabled:
            return
        with self._lock:
            current = {}
            if self.path.is_file():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        current = loaded
                except Exception:
                    current = {}
            for key, value in sections.items():
                if value is not None:
                    current[key] = value
            current["updated_utc"] = utc_now()
            self._write_atomic(self.path, json.dumps(current, indent=2, allow_nan=False) + "\n")

    def save_auto_cal(self, cal_json: str) -> Path | None:
        if not self.enabled:
            return None
        with self._lock:
            dest = self.auto_cal_path
            if self._write_atomic(dest, cal_json.rstrip() + "\n"):
                return dest
            return None

    def clear(self) -> None:
        with self._lock:
            try:
                self.path.unlink(missing_ok=True)
                self.auto_cal_path.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _write_atomic(dest: Path, text: str) -> bool:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            staged = dest.with_name(f".{dest.name}.tmp.{os.getpid()}.{threading.get_ident()}")
            staged.write_text(text, encoding="utf-8")
            os.replace(staged, dest)
            return True
        except OSError:
            return False
