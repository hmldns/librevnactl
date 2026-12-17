"""Structured, machine-readable errors with stable codes and uncertain-write semantics."""
from __future__ import annotations


class ControlError(Exception):
    def __init__(self, code: str, message: str, *, uncertain: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.uncertain = uncertain

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "uncertain": self.uncertain}


def control_error(exc: Exception) -> ControlError:
    if isinstance(exc, ControlError):
        return exc
    if isinstance(exc, TimeoutError):
        return ControlError("timeout", str(exc) or "operation timed out")
    if isinstance(exc, PermissionError):
        return ControlError("permission", str(exc) or "permission denied")
    if isinstance(exc, FileNotFoundError):
        return ControlError("not_found", str(exc) or "file not found")
    if isinstance(exc, ValueError):
        return ControlError("invalid_argument", str(exc))
    return ControlError("device_error", f"{type(exc).__name__}: {exc}")
