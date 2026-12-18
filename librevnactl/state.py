"""Thread-safe shared owner state and bounded subscriber event bus."""
from __future__ import annotations

from collections import deque
from copy import deepcopy
import itertools
import queue
import secrets
import threading
import time

from .errors import ControlError
from .protocol import utc_now

STALE_SECONDS = 15.0
EVENT_KINDS = ("state", "sweep", "progress", "activity", "trace")
ACTIVITY_LIMIT = 200


class Subscription:
    def __init__(self, kinds: set[str], size: int = 256):
        self.kinds = kinds
        self.events: queue.Queue = queue.Queue(maxsize=size)
        self.closed = False


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[Subscription] = set()

    def subscribe(self, kinds: set[str]) -> Subscription:
        sub = Subscription(kinds)
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            self._subscribers.discard(sub)
        sub.closed = True

    def wants(self, kind: str) -> bool:
        with self._lock:
            return any(kind in sub.kinds for sub in self._subscribers)

    def publish(self, kind: str, data: dict) -> None:
        event = {"event": kind, "data": data}
        with self._lock:
            for sub in list(self._subscribers):
                if kind not in sub.kinds:
                    continue
                if kind == "progress" and sub.events.qsize() >= 128:
                    continue
                try:
                    sub.events.put_nowait(event)
                except queue.Full:
                    if kind == "progress":
                        continue
                    self._subscribers.remove(sub)
                    sub.closed = True
                    while not sub.events.empty():
                        try:
                            sub.events.get_nowait()
                        except queue.Empty:
                            break
                    sub.events.put_nowait({
                        "event": "error",
                        "data": {
                            "code": "slow_consumer",
                            "message": "subscription overflow; sweeps were not delivered",
                            "uncertain": False,
                        },
                    })


class StateStore:
    def __init__(self, identity, bus: EventBus | None = None):
        self.lock = threading.RLock()
        self.identity = identity
        self.bus = bus or EventBus()
        self.device: dict = {}
        self.hardware_status: dict | None = None
        self.settings: dict = {
            "start_hz": 100_000,
            "stop_hz": 6_000_000_000,
            "points": 501,
            "ifbw_hz": 5000,
            "power_dbm": -10.0,
            "dwell_us": 0,
            "excited_ports": [1, 2],
            "log_sweep": False,
            "suppress_peaks": True,
            "fixed_power": True,
            "harmonic": False,
            "averaging": 1,
            "ref_in": "internal",
            "ref_out_hz": 0,
            "dut_name": "",
            "preset": None,
            "view": {"charts": ["s11_db", "s21_db"], "threshold_db": -10.0},
        }
        self.calibration: dict = {
            "enabled": False,
            "active": False,
            "source": None,
            "type": "None",
            "ports": [],
            "interpolation": "none",
            "setup": "",
            "params": None,
            "auto_cal": None,
            "info": None,
        }
        self.deembedding: dict = {
            "port1": {"delay_s": 0.0, "dc_loss_db": 0.0, "loss_db": 0.0, "ref_freq_hz": 0.0},
            "port2": {"delay_s": 0.0, "dc_loss_db": 0.0, "loss_db": 0.0, "ref_freq_hz": 0.0},
            "z0_ohm": 50.0,
        }
        self.connection = "connecting"
        self.last_error: dict | None = None
        self.retry_at: float | None = None
        self.waiting: str | None = None  # absent | permission | busy | not_responding
        self.generation = 0
        self.acquiring = True
        self.sweep: dict | None = None      # latest processed sweep
        self.raw_sweep: dict | None = None  # latest uncorrected sweep
        self.sweep_times: list[float] = []
        self.activity: deque[dict] = deque(maxlen=ACTIVITY_LIMIT)
        self.clients: dict[int, dict] = {}
        self._client_ids = itertools.count(1)
        self.control: dict | None = None  # {"holder", "purpose", "since_utc", "token"}
        self.memories: dict[str, dict] = {}
        self.markers: list[dict] = []

    def update_device(self, values: dict) -> None:
        with self.lock:
            self.device.update(values)
        self.publish()

    def update_hardware_status(self, status: dict) -> None:
        with self.lock:
            changed = self.hardware_status != status
            self.hardware_status = dict(status)
        if changed:
            self.publish()

    def update_settings(self, values: dict) -> None:
        with self.lock:
            self.settings.update(values)
        self.publish()

    def update_calibration(self, values: dict) -> None:
        with self.lock:
            self.calibration.update(values)
        self.publish()

    def update_deembedding(self, values: dict) -> None:
        with self.lock:
            self.deembedding.update(values)
        self.publish()

    def transition(self, state: str, *, error=None, retry_at=None, waiting=None) -> None:
        with self.lock:
            if state == "connected" and self.connection != "connected":
                self.generation += 1
            self.connection = state
            self.last_error = error
            self.retry_at = retry_at
            self.waiting = waiting
        self.publish()

    def set_acquiring(self, running: bool) -> None:
        with self.lock:
            self.acquiring = running
        self.publish()

    def emit_progress(self, chunk: dict) -> None:
        if self.bus.wants("progress"):
            self.bus.publish("progress", chunk)

    def add_sweep(self, sweep: dict, raw_sweep: dict | None = None) -> dict:
        now = time.monotonic()
        with self.lock:
            was_stale = self.sweep is None or (now - self.sweep["sample_monotonic"] > STALE_SECONDS)
            seq = (self.sweep or {}).get("seq", 0) + 1
            enriched = {
                **sweep,
                "seq": seq,
                "generation": self.generation,
                "sample_monotonic": now,
                "timestamp_utc": utc_now(),
            }
            self.sweep = enriched
            if raw_sweep is not None:
                self.raw_sweep = raw_sweep
            self.sweep_times = [t for t in self.sweep_times if now - t < 10.0] + [now]
            interp = sweep.get("cal_interpolation")
            if interp is not None:
                self.calibration["interpolation"] = interp
        self.bus.publish("sweep", enriched)
        if was_stale:
            self.publish()
        return enriched

    def sweep_rate(self) -> float | None:
        times = self.sweep_times
        if len(times) < 2 or time.monotonic() - times[-1] > 10.0:
            return None
        return (len(times) - 1) / (times[-1] - times[0]) if times[-1] > times[0] else None

    # -- collaboration -------------------------------------------------------------------

    def record(self, actor: str, op: str, summary: str, *, source: str = "client") -> None:
        entry = {"timestamp_utc": utc_now(), "actor": actor, "op": op, "summary": summary, "source": source}
        with self.lock:
            self.activity.append(entry)
        self.bus.publish("activity", entry)
        self.publish()

    def join(self, actor: str, kind: str) -> int:
        with self.lock:
            cid = next(self._client_ids)
            self.clients[cid] = {"id": cid, "actor": actor, "kind": kind, "since_utc": utc_now()}
        self.publish()
        return cid

    def leave(self, cid: int) -> None:
        with self.lock:
            removed = self.clients.pop(cid, None)
        if removed is not None:
            self.publish()

    def check_control(self, token: str | None) -> None:
        with self.lock:
            if self.control is None:
                return
            if token and secrets.compare_digest(token, self.control["token"]):
                return
            holder = self.control["holder"]
            purpose = self.control["purpose"]
            raise ControlError("locked", f"control is locked by {holder} ({purpose}); use 'take' to override")

    def take_lock(self, actor: str, purpose: str, existing_token: str | None = None) -> str:
        with self.lock:
            if self.control is not None:
                if existing_token and secrets.compare_digest(existing_token, self.control["token"]):
                    self.control["purpose"] = purpose
                    self.control["holder"] = actor
                    self.publish()
                    return self.control["token"]
                raise ControlError("locked", f"control is already locked by {self.control['holder']} ({self.control['purpose']})")
            token = secrets.token_urlsafe(18)
            self.control = {"holder": actor, "purpose": purpose, "since_utc": utc_now(), "token": token}
        self.publish()
        return token

    def release_lock(self, token: str | None, *, force: bool = False) -> dict | None:
        with self.lock:
            if self.control is None:
                return None
            if not force and (not token or not secrets.compare_digest(token, self.control["token"])):
                raise ControlError("locked", f"control is held by {self.control['holder']}; pass matching --lock or use 'take'")
            old = self.control
            self.control = None
        self.publish()
        return old

    def report(self) -> dict:
        with self.lock:
            retry_in = max(0.0, self.retry_at - time.monotonic()) if self.retry_at else None
            control_pub = None if self.control is None else {k: v for k, v in self.control.items() if k != "token"}
            mems = [
                {
                    "name": name,
                    "by": item["by"],
                    "timestamp_utc": item["timestamp_utc"],
                    "start_hz": item["start_hz"],
                    "stop_hz": item["stop_hz"],
                    "points": item["points"],
                }
                for name, item in self.memories.items()
            ]
            return {
                "identity": self.identity.as_dict(),
                "device": deepcopy(self.device),
                "hardware_status": deepcopy(self.hardware_status),
                "connection": {
                    "state": self.connection,
                    "generation": self.generation,
                    "waiting_for": self.waiting,
                    "retry_in_s": retry_in,
                    "last_error": deepcopy(self.last_error),
                },
                "acquisition": {
                    "running": self.acquiring,
                    "sweep_seq": (self.sweep or {}).get("seq"),
                    "sweep_duration_s": (self.sweep or {}).get("duration_s"),
                    "sweeps_per_s": self.sweep_rate(),
                },
                "settings": deepcopy(self.settings),
                "calibration": deepcopy(self.calibration),
                "deembedding": deepcopy(self.deembedding),
                "markers": deepcopy(self.markers),
                "memories": mems,
                "control": control_pub,
                "clients": list(self.clients.values()),
                "activity": list(self.activity)[-50:],
            }

    def publish(self) -> None:
        if self.bus.wants("state"):
            self.bus.publish("state", self.report())
