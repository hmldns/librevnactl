"""Single USB-owner thread: passive sysfs reconnect, startup preloading, sweep loop."""
from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import queue
import threading
import time

from .config import AppConfig
from .control import Controller, ProcessingPipeline
from .driver import LibreVNA
from .errors import ControlError, control_error
from .identity import Identity, presence
from .librecal import LibreCAL
from .library import Library
from .protocol import ReferenceSettings, utc_now
from .session import SessionStore
from .state import StateStore

SHUTDOWN_GRACE = 3.0
RETRY_SECONDS = 3.0
POLL_SECONDS = 0.5
STATUS_REFRESH_SECONDS = 3.0
FAILURES = frozenset({"device_error", "timeout", "not_responding", "protocol", "uncertain_write", "permission", "disconnected", "busy"})
WAITING = {
    "absent": ("absent", "LibreVNA not found on USB {where}; plug it in or power it on"),
    "no_access": ("permission", "no read/write access to {where}; run: sudo librevnactl permissions install"),
    "busy": ("busy", "LibreVNA {where} is claimed by another process (e.g. LibreVNA-GUI); disconnect it to attach"),
}


def log_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state"
    return Path(base) / "librevnactl" / "owner.log"


class EventLog:
    LIMIT = 1 << 20

    def __init__(self, path: Path | None = None, *, enabled: bool = True):
        self.path, self.enabled, self.last = path or log_path(), enabled, None

    def write(self, event: str, **fields) -> None:
        key = (event, fields.get("code"), fields.get("message"))
        if not self.enabled or key == self.last:
            return
        self.last = key
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > self.LIMIT:
                self.path.replace(self.path.with_name(self.path.name + ".1"))
            with self.path.open("a", encoding="utf-8") as target:
                target.write(json.dumps({"timestamp_utc": utc_now(), "event": event, **fields}) + "\n")
        except OSError:
            pass


@dataclass
class Job:
    operation: str
    params: dict
    future: Future
    deadline: float


class DeviceWorker:
    def __init__(
        self,
        identity: Identity,
        *,
        app_config: AppConfig | None = None,
        timeout: float = 2.0,
        factory=LibreVNA,
        reconnect: bool = True,
        detect=None,
        log: EventLog | None = None,
        library: Library | None = None,
        session: SessionStore | None = None,
        librecal_factory=LibreCAL,
    ):
        self.identity = identity
        self.app_config = app_config
        self.store = StateStore(identity)
        self.library = library or Library()
        self.pipeline = ProcessingPipeline()
        self.timeout = timeout
        self.factory = factory
        self.librecal_factory = librecal_factory
        self.reconnect = reconnect
        hardware = factory is LibreVNA
        persist = hardware and (app_config.persist_state if app_config is not None else True)
        self.session = session if session is not None else SessionStore(enabled=persist)
        self.detect = detect or (presence if hardware else (lambda _ident: ("ready", ())))
        self.log = log or EventLog(enabled=hardware)
        self.connecting = None
        self.attempted = False
        self.startup_applied = False
        self.next_attempt = 0.0
        self.next_status = 0.0
        self.seen = None
        self.jobs: queue.Queue[Job] = queue.Queue(maxsize=64)
        self.stopping = threading.Event()
        self.finished = threading.Event()
        self.thread = threading.Thread(target=self._run, name="librevna-usb-owner", daemon=True)
        self.device = None
        self.controller: Controller | None = None
        self.trace_start = time.monotonic()

    def start(self) -> None:
        self.thread.start()

    def submit(self, operation: str, params: dict, timeout: float = 30.0) -> Future:
        future: Future = Future()
        if self.stopping.is_set() or self.finished.is_set():
            future.set_exception(ControlError("stopped", "device owner has stopped"))
        elif self.controller is None and operation != "stop":
            future.set_exception(ControlError("disconnected", "device is not ready; command was not queued"))
        else:
            try:
                self.jobs.put_nowait(Job(operation, params, future, time.monotonic() + timeout))
            except queue.Full:
                future.set_exception(ControlError("busy", "command queue is full; no command was sent"))
        return future

    def stop(self) -> None:
        if self.stopping.is_set():
            return
        self.stopping.set()
        device = self.device or self.connecting
        if device is not None:
            timer = threading.Timer(SHUTDOWN_GRACE, device.cancel.set)
            timer.daemon = True
            timer.start()

    def join(self) -> None:
        if self.thread.ident is not None:
            self.thread.join()

    def trace(self, direction: str, data: bytes) -> None:
        if self.store.bus.wants("trace"):
            self.store.bus.publish("trace", {
                "timestamp_utc": utc_now(),
                "elapsed_s": time.monotonic() - self.trace_start,
                "direction": direction,
                "hex": data[:128].hex(" "),
                "length": len(data),
            })

    def _disconnect(self, error: ControlError, delay: float = 0.0) -> None:
        if self.device is not None:
            s = self.store.settings
            self.log.write(
                "lost", code=error.code, message=str(error),
                range_hz=[s.get("start_hz"), s.get("stop_hz")],
                points=s.get("points"), ifbw_hz=s.get("ifbw_hz"),
                sweep_seq=(self.store.sweep or {}).get("seq"),
            )
            try:
                self.device.close()
            except Exception:
                pass
        else:
            self.log.write("failed", code=error.code, message=str(error))
        self.device = None
        self.controller = None
        self.next_attempt = time.monotonic() + delay
        self._fail_pending(ControlError("disconnected", "connection lost; queued commands were not sent"))
        waiting = error.code if error.code in ("busy", "permission", "absent") else (
            "not_responding" if error.code in ("not_responding", "timeout") else None
        )
        self.store.transition(
            "reconnecting" if self.reconnect else "error",
            error=error.as_dict(),
            retry_at=self.next_attempt if self.reconnect else None,
            waiting=waiting,
        )

    def _fail_pending(self, error: ControlError) -> None:
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                break
            if job.future.set_running_or_notify_cancel():
                job.future.set_exception(error)

    def _job(self, wait: float = 0.0) -> None:
        try:
            job = self.jobs.get(timeout=wait) if wait > 0 else self.jobs.get_nowait()
        except queue.Empty:
            return
        if not job.future.set_running_or_notify_cancel():
            return
        try:
            if time.monotonic() > job.deadline:
                raise ControlError("timeout", "command expired in queue; no command was sent")
            if job.operation == "stop":
                self.stop()
                result = self.store.report()
            elif self.controller is None:
                raise ControlError("disconnected", "device is disconnected; command was not sent")
            else:
                result = self.controller.execute(job.operation, job.params)
            job.future.set_result(result)
        except Exception as exc:
            err = control_error(exc)
            job.future.set_exception(err)
            if err.code in FAILURES:
                self._disconnect(err, RETRY_SECONDS)

    def _connect(self) -> None:
        if self.factory is LibreVNA and (self.identity.location or self.identity.serial):
            try:
                self.identity = self.identity.resolve()
            except ControlError:
                pass
        self.store.identity = self.identity
        target_loc = self.identity.location if (self.identity.pin_location or not self.identity.serial) else None
        device = self.connecting = self.factory(
            location=target_loc,
            serial=self.identity.serial,
            timeout=self.timeout,
            trace=self.trace,
        )
        try:
            device.open()
            info = device.info()
            if info.get("location") and info["location"] != self.identity.location:
                self.identity = replace(self.identity, location=info["location"])
                self.store.identity = self.identity
            self.store.update_device(info)
            try:
                self.store.update_hardware_status(device.status())
            except Exception:
                pass
            controller = Controller(
                device, self.store, self.library, self.pipeline, self.session,
                librecal_factory=self.librecal_factory,
            )
            if not self.startup_applied:
                controller.apply_startup_config(self.app_config)
                self.startup_applied = True
            else:
                ref_in = self.store.settings.get("ref_in", "internal")
                ref_out = self.store.settings.get("ref_out_hz", 0)
                if ref_in != "internal" or ref_out != 0:
                    device.set_reference(ReferenceSettings(ref_in=ref_in, ref_out_hz=ref_out))
        except BaseException:
            device.close()
            raise
        finally:
            self.connecting = None
        self.device, self.controller = device, controller
        self.next_status = time.monotonic() + STATUS_REFRESH_SECONDS
        self.log.write(
            "connected", location=self.identity.location, serial=info.get("serial"),
            firmware=device.firmware,
        )
        self.store.transition("connected")

    def _wait_for_device(self) -> bool:
        if self.attempted and not self.reconnect:
            return False
        try:
            status, token = self.detect(self.identity)
        except OSError:
            status, token = "absent", ()
        changed, self.seen = (status, token) != self.seen, (status, token)
        if status != "ready":
            if changed:
                code, tmpl = WAITING[status]
                where = self.identity.serial or self.identity.location or "auto"
                err = ControlError(code, tmpl.format(where=where))
                self.log.write("waiting", code=code, message=str(err))
                self.store.transition("waiting", error=err.as_dict(), waiting=code)
            return False
        return changed or time.monotonic() >= self.next_attempt

    def _run(self) -> None:
        try:
            while not self.stopping.is_set():
                if self.device is None:
                    self._job()
                    if self.stopping.is_set():
                        break
                    if not self._wait_for_device():
                        self.stopping.wait(POLL_SECONDS)
                        continue
                    self.attempted = True
                    self.store.transition("connecting", error=self.store.last_error, waiting=self.store.waiting)
                    try:
                        self._connect()
                    except Exception as exc:
                        self._disconnect(control_error(exc), RETRY_SECONDS)
                    continue

                acquiring = self.store.acquiring and self.store.bus.wants("sweep")
                self._job(0.0 if acquiring else 0.05)
                if self.stopping.is_set() or self.device is None:
                    continue
                if acquiring and self.controller is not None:
                    try:
                        self.controller.acquire_one(
                            abort_check=lambda: self.stopping.is_set() or (not self.store.acquiring) or (not self.jobs.empty()),
                        )
                    except Exception as exc:
                        err = control_error(exc)
                        if not self.stopping.is_set():
                            self._disconnect(err, RETRY_SECONDS)
                        continue
                elif time.monotonic() >= self.next_status and self.controller is not None:
                    try:
                        self.controller.refresh_status()
                    except Exception as exc:
                        err = control_error(exc)
                        if not self.stopping.is_set():
                            self._disconnect(err, RETRY_SECONDS)
                        continue
                    self.next_status = time.monotonic() + STATUS_REFRESH_SECONDS
        finally:
            self._fail_pending(ControlError("stopped", "device owner stopped"))
            if self.device is not None:
                try:
                    self.device.close()
                except Exception:
                    pass
                self.device = None
            self.store.transition("stopped")
            self.finished.set()
