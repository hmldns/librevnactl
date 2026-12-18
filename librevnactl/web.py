"""Collaborative token-authenticated Web UI served by the owner (HTTP + SSE)."""
from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import errno
import hmac
import ipaddress
import json
import os
from pathlib import Path
import queue
import secrets
import socket
import threading
from urllib.parse import parse_qs, urlsplit

from . import __version__, mathlib, touchstone
from .control import WRITES
from .errors import ControlError, control_error
from .ipc import check_actor
from .library import default_cal_filename

COOKIE = "librevnactl_token"
STATIC = {
    "index.html": "text/html; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "charts.js": "text/javascript; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
}
MAX_BODY = 8 << 20  # allow uploading format-3 .cal files
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class WebConfig:
    listen: str = "127.0.0.1"
    port: int = 8794
    token: str | None = None
    allow_port_fallback: bool = False
    require_token: bool = False


def token_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state"
    return Path(base) / "librevnactl" / "web-token"


def load_token(path: Path | None = None) -> str:
    dest = path or token_path()
    try:
        tok = dest.read_text(encoding="utf-8").strip()
        if len(tok) >= 24:
            return tok
    except FileNotFoundError:
        pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(24)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as target:
        target.write(tok + "\n")
    return tok


def is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def lan_address() -> str | None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True


class WebServer:
    def __init__(self, hub, store, config: WebConfig):
        self.hub, self.store, self.config = hub, store, config
        self.token = config.token or (load_token() if config.require_token else "")
        self.closing = threading.Event()
        self.server: _Server | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> "WebServer":
        family = socket.AF_INET6 if ":" in self.config.listen else socket.AF_INET
        _Server.address_family = family
        candidates = [self.config.port]
        if self.config.allow_port_fallback and self.config.port > 0:
            candidates.extend(range(self.config.port + 1, min(65535, self.config.port + 16)))
            candidates.append(0)
        last_exc: OSError | None = None
        for port in candidates:
            try:
                self.server = _Server((self.config.listen, port), _Handler)
                break
            except OSError as exc:
                last_exc = exc
                if exc.errno == errno.EADDRINUSE and self.config.allow_port_fallback:
                    continue
                raise ControlError("web", f"cannot listen on {self.config.listen}:{port}: {exc}") from exc
        if self.server is None:
            raise ControlError("web", f"cannot listen on {self.config.listen}:{self.config.port}: {last_exc}")
        self.server.app = self
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.2}, name="librevna-web", daemon=True
        )
        self.thread.start()
        return self

    @property
    def port(self) -> int:
        assert self.server is not None
        return self.server.server_address[1]

    def public(self) -> dict:
        host = self.config.listen
        lan = not is_loopback(host)
        shown = (lan_address() or socket.gethostname()) if lan and host in ("0.0.0.0", "::") else host
        shown = f"[{shown}]" if ":" in shown else shown
        return {
            "url": f"http://{'localhost' if not lan else shown}:{self.port}/",
            "listen": host,
            "port": self.port,
            "lan": lan,
            "require_token": self.config.require_token,
        }

    def link(self) -> str:
        url = self.public()["url"]
        return f"{url}?token={self.token}" if self.config.require_token else url

    def close(self) -> None:
        self.closing.set()
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


class _Handler(BaseHTTPRequestHandler):
    server_version = f"librevnactl/{__version__}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args) -> None:
        pass

    @property
    def app(self) -> WebServer:
        return self.server.app

    def _host_allowed(self) -> bool:
        if not is_loopback(self.app.config.listen):
            return True
        host = self.headers.get("Host") or ""
        name = host[1 : host.index("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0]
        return name in LOOPBACK_NAMES

    def _token(self) -> str | None:
        auth = self.headers.get("Authorization") or ""
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return None

    def _authorized(self) -> bool:
        if not self.app.config.require_token:
            return True
        tok = self._token()
        return tok is not None and hmac.compare_digest(tok.encode(), self.app.token.encode())

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or urlsplit(origin).netloc == self.headers.get("Host")

    def _send(self, status: int, body: bytes, content_type: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'",
        )
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, value: dict) -> None:
        self._send(status, json.dumps(value, allow_nan=False).encode("utf-8"), "application/json")

    def _error(self, error: ControlError) -> None:
        status = {
            "invalid_argument": 400, "confirm": 400, "refused": 403, "locked": 409,
            "not_found": 404, "no_data": 404, "exists": 409, "full": 409,
            "unauthorized": 401, "forbidden": 403, "disconnected": 503, "stopped": 503, "busy": 503,
            "librecal_busy": 409, "librecal_permission": 403, "librecal_timeout": 504, "librecal_error": 502,
        }.get(error.code, 500)
        self._json(status, {"error": error.as_dict()})

    def _deny(self) -> bool:
        if not self._host_allowed():
            self._error(ControlError("forbidden", "unexpected Host header; open the link from `librevnactl web`"))
            return True
        if not self._authorized():
            if self.path.startswith("/api/"):
                self._error(ControlError("unauthorized", "missing or wrong access token"))
            else:
                self._send(
                    401,
                    b"<!doctype html><title>librevnactl</title><p>Open the link printed by <code>librevnactl web</code>.</p>",
                    "text/html; charset=utf-8",
                )
            return True
        return False

    def _actor(self, query: dict) -> str:
        raw = (query.get("actor") or ["web"])[0]
        try:
            return check_actor(raw)
        except ControlError:
            return "web"

    def _static(self, name: str) -> None:
        data = files("librevnactl").joinpath(f"web/{name}").read_bytes()
        self._send(200, data, STATIC[name])

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path == "/" and "token" in query:
            if not self._host_allowed():
                return self._error(ControlError("forbidden", "unexpected Host header"))
            if not hmac.compare_digest(query["token"][0].encode(), self.app.token.encode()):
                return self._send(401, b"wrong token", "text/plain")
            return self._send(
                303, b"", "text/plain",
                {"Location": "/", "Set-Cookie": f"{COOKIE}={self.app.token}; HttpOnly; SameSite=Strict; Path=/"},
            )
        if self._deny():
            return
        try:
            if url.path in ("/", "/index.html"):
                return self._static("index.html")
            if url.path.startswith("/static/") and url.path[8:] in STATIC:
                return self._static(url.path[8:])
            if url.path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if url.path == "/api/events":
                return self._events(query)
            if url.path == "/api/describe":
                return self._json(200, {"result": self.app.hub.request("describe", actor=self._actor(query))})
            if url.path == "/api/export":
                return self._export(query)
            if url.path == "/api/cal.cal":
                res = self.app.hub.request("cal_export_json", actor=self._actor(query))
                cal = self.app.store.calibration
                cinfo = cal.get("info") or {}
                s = self.app.store.settings
                fname = default_cal_filename(
                    cal.get("type") or "SOLT",
                    cal.get("ports") or s.get("excited_ports") or [1, 2],
                    cinfo.get("start_hz") if cinfo.get("start_hz") is not None else s.get("start_hz", 0),
                    cinfo.get("stop_hz") if cinfo.get("stop_hz") is not None else s.get("stop_hz", 0),
                    cinfo.get("points") or s.get("points", 501),
                    setup_name=cal.get("setup") or "",
                )
                return self._send(
                    200, res["json"].encode("utf-8"), "application/json",
                    {"Content-Disposition": f'attachment; filename="{fname}"'},
                )
            self._send(404, b"not found", "text/plain")
        except Exception as exc:
            self._error(control_error(exc))

    def do_POST(self) -> None:
        if self._deny():
            return
        if not self._same_origin():
            return self._error(ControlError("forbidden", "cross-origin POST refused"))
        url = urlsplit(self.path)
        if url.path != "/api/op":
            return self._send(404, b"not found", "text/plain")
        try:
            length = int(self.headers.get("Content-Length") or "0")
            if length < 0 or length > MAX_BODY:
                raise ControlError("invalid_argument", "request body too large")
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            op = body.get("op")
            params = body.get("params") or {}
            actor = check_actor(body.get("actor") or "web")
            lock = body.get("lock")
            if op == "cal_librecal":
                timeout = 3600.0
            elif op in ("librecal_detect_ports", "cal_measure", "deembed_autofit", "sweep"):
                timeout = 180.0
            else:
                timeout = 30.0
            res = self.app.hub.request(op, params, actor=actor, lock=lock, timeout=timeout)
            self._json(200, {"result": res})
        except Exception as exc:
            err = control_error(exc)
            if err.code == "protocol" and locals().get("op") in WRITES:
                err = ControlError("uncertain_write", err.message, uncertain=True)
            self._error(err)

    def _export(self, query: dict) -> None:
        source = (query.get("source") or ["live"])[0]
        ports = int((query.get("ports") or ["2"])[0])
        dut = (query.get("dut") or [self.app.store.settings.get("dut_name") or ""])[0].strip()
        if source == "live":
            data = self.app.hub.request("latest", actor=self._actor(query))
        else:
            data = self.app.hub.request("memory_get", {"name": source}, actor=self._actor(query))
        comments = [f"Exported from librevnactl {__version__} (cal={data.get('cal_interpolation', 'none')})"]
        if dut:
            comments.insert(0, f"DUT: {dut}")
        text = touchstone.render(
            data["frequencies_hz"],
            mathlib.as_complex(data["s11"]),
            mathlib.as_complex(data["s21"]),
            mathlib.as_complex(data["s12"]),
            mathlib.as_complex(data["s22"]),
            ports=ports,
            comments=comments,
            z0=float(data.get("z0_ohm", 50.0)),
        )
        filename = touchstone.default_filename(data, ports=ports, dut_name=dut, source=source)
        self._send(
            200, text.encode("utf-8"), "text/plain; charset=utf-8",
            {"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    def _events(self, query: dict) -> None:
        actor = self._actor(query)
        sub = self.app.store.bus.subscribe({"state", "sweep", "progress", "activity"})
        cid = self.app.store.join(actor, "web")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(kind: str, data: dict) -> None:
            payload = f"event: {kind}\ndata: {json.dumps(data, allow_nan=False)}\n\n".encode("utf-8")
            self.wfile.write(payload)
            self.wfile.flush()

        try:
            emit("ready", {"client": cid, "state": self.app.store.report(), "sweep": self.app.store.sweep})
            while not self.app.closing.is_set() and not sub.closed:
                try:
                    ev = sub.events.get(timeout=15.0)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if ev["event"] == "error":
                    emit("failure", ev["data"])
                    break
                emit(ev["event"], ev["data"])
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.app.store.bus.unsubscribe(sub)
            self.app.store.leave(cid)
