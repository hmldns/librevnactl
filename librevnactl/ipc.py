"""Private, versioned Unix-socket RPC v1 and flock ownership (matching nanovnactl/tinysactl)."""
from __future__ import annotations

from concurrent.futures import TimeoutError as FutureTimeout
import fcntl
import json
import os
from pathlib import Path
import queue
import socket
import socketserver
import threading
import uuid

from .errors import ControlError, control_error
from .identity import Identity, runtime_dir
from .state import EVENT_KINDS

VERSION = 1
MAX_LINE = 16 * 1024 * 1024  # 4501-pt 4-param sweeps & JSON calibration exports


def encode_message(value: dict) -> bytes:
    return (json.dumps(value, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")


def decode_message(line: bytes) -> dict:
    if not line or len(line) > MAX_LINE or not line.endswith(b"\n"):
        raise ControlError("protocol", "missing, oversized or incomplete RPC message")

    def bad_constant(value):
        raise ValueError(f"invalid JSON number: {value}")

    try:
        message = json.loads(line, parse_constant=bad_constant)
        if not isinstance(message, dict) or message.get("v") != VERSION:
            raise ValueError("unsupported RPC version")
        return message
    except (ValueError, UnicodeError) as exc:
        raise ControlError("protocol", f"invalid RPC message: {exc}") from exc


class Ownership:
    def __init__(self, path: Path):
        self.path, self.fd = path, None

    def acquire(self) -> "Ownership":
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.close()
            raise ControlError("busy", "another librevnactl process owns this LibreVNA") from exc
        return self

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self) -> "Ownership":
        return self.acquire()

    def __exit__(self, *args) -> None:
        self.close()


class Endpoint:
    def __init__(self, identity: Identity, root: Path | None = None):
        self.identity = identity
        self.root = root if root is not None else runtime_dir()
        self.socket = self.root / f"{identity.key}.sock"
        self.metadata = self.root / f"{identity.key}.json"
        self.lock = self.root / f"{identity.key}.lock"


class ServiceAbsent(ControlError):
    def __init__(self) -> None:
        super().__init__("no_service", "no device service is listening")


def check_actor(actor) -> str:
    if not isinstance(actor, str) or not 0 < len(actor) <= 64 or not actor.isprintable():
        raise ControlError("invalid_argument", "actor must be 1-64 printable characters")
    return actor


def known_services(root: Path | None = None) -> list[dict]:
    folder = root if root is not None else runtime_dir()
    out: list[dict] = []
    if not folder.is_dir():
        return out
    for meta in sorted(folder.glob("*.json")):
        try:
            info = json.loads(meta.read_text(encoding="utf-8"))
            sock = folder / f"{meta.stem}.sock"
            if sock.exists():
                out.append(info)
        except Exception:
            continue
    return out


class Client:
    def __init__(
        self,
        endpoint: Endpoint,
        timeout: float = 30.0,
        *,
        actor: str = "unknown",
        lock: str | None = None,
        writes: frozenset[str] = frozenset(),
    ):
        self.endpoint = endpoint
        self.timeout = timeout
        self.actor = check_actor(actor)
        self.lock = lock
        self.writes = writes

    def _connect(self, timeout: float | None = None) -> socket.socket:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(self.timeout if timeout is None else timeout)
        try:
            conn.connect(str(self.endpoint.socket))
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            conn.close()
            raise ServiceAbsent() from exc
        except Exception as exc:
            conn.close()
            raise control_error(exc) from exc
        return conn

    def _request(self, operation: str, params: dict | None, *, timeout: float | None = None) -> dict:
        req = {
            "v": VERSION,
            "id": uuid.uuid4().hex,
            "op": operation,
            "params": params or {},
            "timeout": self.timeout if timeout is None else timeout,
            "actor": self.actor,
        }
        if self.lock:
            req["lock"] = self.lock
        return req

    def request(self, operation: str, params: dict | None = None, *, timeout: float | None = None) -> dict:
        eff_timeout = timeout
        if eff_timeout is None:
            if operation == "cal_librecal":
                eff_timeout = max(self.timeout, 3600.0)
            elif operation in ("librecal_detect_ports", "cal_measure", "deembed_autofit", "sweep"):
                eff_timeout = max(self.timeout, 180.0)
            else:
                eff_timeout = self.timeout
        req = self._request(operation, params, timeout=eff_timeout)
        packet = encode_message(req)
        conn = self._connect(timeout=eff_timeout + 5.0)
        try:
            with conn, conn.makefile("rb") as src:
                conn.sendall(packet)
                resp = decode_message(src.readline(MAX_LINE + 1))
                if resp.get("id") != req["id"]:
                    raise ControlError("protocol", "RPC response id mismatch")
                if "error" in resp:
                    err = resp["error"]
                    raise ControlError(err["code"], err["message"], uncertain=err.get("uncertain", False))
                return resp["result"]
        except ControlError as exc:
            if exc.code == "protocol" and operation in self.writes:
                raise ControlError("uncertain_write", f"{exc}; inspect status before retrying", uncertain=True) from exc
            raise
        except (OSError, ValueError, KeyError, TypeError) as exc:
            uncertain = operation in self.writes
            raise ControlError(
                "uncertain_write" if uncertain else "rpc_error",
                f"service connection failed: {exc}; no direct-access retry was attempted",
                uncertain=uncertain,
            ) from exc

    def events(self, kinds=("state",), client: str = "cli"):
        conn = self._connect()
        req = self._request("subscribe", {"events": list(kinds), "client": client})
        conn.settimeout(None)
        try:
            with conn, conn.makefile("rb") as src:
                conn.sendall(encode_message(req))
                while True:
                    raw = src.readline(MAX_LINE + 1)
                    if not raw:
                        return
                    ev = decode_message(raw)
                    if "error" in ev:
                        err = ev["error"]
                        raise ControlError(err["code"], err["message"])
                    yield ev
        except (OSError, ValueError) as exc:
            raise ControlError("rpc_error", f"event stream closed: {exc}") from exc


class _UnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


class Service:
    """Unix-socket RPC v1 server fronting a Hub + StateStore."""

    def __init__(self, endpoint: Endpoint, hub, store, *, extra: dict | None = None):
        self.endpoint = endpoint
        self.hub = hub
        self.store = store
        self.extra = extra or {}
        self.ownership = Ownership(endpoint.lock)
        self.server: _UnixServer | None = None
        self.thread: threading.Thread | None = None
        self.closing = threading.Event()

    def start(self) -> "Service":
        self.ownership.acquire()
        self.endpoint.socket.unlink(missing_ok=True)
        old_umask = os.umask(0o177)
        try:
            self.server = _UnixServer(str(self.endpoint.socket), _Handler)
        finally:
            os.umask(old_umask)
        os.chmod(self.endpoint.socket, 0o600)
        self.server.service = self
        meta = {"pid": os.getpid(), "identity": self.endpoint.identity.as_dict(), **self.extra}
        fd = os.open(self.endpoint.metadata, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(meta, f)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.2},
                                       name="librevna-rpc", daemon=True)
        self.thread.start()
        return self

    def close(self) -> None:
        self.closing.set()
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass
            self.server = None
        self.endpoint.socket.unlink(missing_ok=True)
        self.endpoint.metadata.unlink(missing_ok=True)
        self.ownership.close()


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        svc: Service = self.server.service
        raw = self.rfile.readline(MAX_LINE + 1)
        if not raw:
            return
        req_id = None
        try:
            msg = decode_message(raw)
            req_id = msg.get("id")
            op = msg.get("op")
            params = msg.get("params") or {}
            actor = check_actor(msg.get("actor") or "unknown")
            lock = msg.get("lock")
            timeout = float(msg.get("timeout") or 30.0)
        except Exception as exc:
            err = control_error(exc)
            self._send({"v": VERSION, "id": req_id, "error": err.as_dict()})
            return

        if op == "subscribe":
            self._handle_subscribe(svc, params, actor)
            return

        try:
            fut = svc.hub.submit(op, params, actor=actor, lock=lock, timeout=timeout)
            result = fut.result(timeout=timeout + 5.0)
            self._send({"v": VERSION, "id": req_id, "result": result})
        except FutureTimeout:
            self._send({"v": VERSION, "id": req_id, "error": ControlError("timeout", "operation timed out").as_dict()})
        except Exception as exc:
            self._send({"v": VERSION, "id": req_id, "error": control_error(exc).as_dict()})

    def _handle_subscribe(self, svc: Service, params: dict, actor: str) -> None:
        kinds = set(params.get("events") or ("state",))
        if not kinds or kinds - set(EVENT_KINDS):
            self._send({"v": VERSION, "error": ControlError("invalid_argument", "unknown event kind").as_dict()})
            return
        kind_name = str(params.get("client") or "cli")[:32]
        sub = svc.store.bus.subscribe(kinds)
        cid = svc.store.join(actor, kind_name)
        try:
            self._send({"v": VERSION, "event": "ready", "data": svc.store.report()})
            if "sweep" in kinds and svc.store.sweep is not None:
                self._send({"v": VERSION, "event": "sweep", "data": svc.store.sweep})
            while not svc.closing.is_set() and not sub.closed:
                try:
                    ev = sub.events.get(timeout=0.25)
                except queue.Empty:
                    continue
                if ev["event"] == "error":
                    self._send({"v": VERSION, "error": ev["data"]})
                    break
                self._send({"v": VERSION, **ev})
        except OSError:
            pass
        finally:
            svc.store.bus.unsubscribe(sub)
            svc.store.leave(cid)

    def _send(self, payload: dict) -> None:
        self.wfile.write(encode_message(payload))
        self.wfile.flush()
