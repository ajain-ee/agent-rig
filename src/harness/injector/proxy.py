"""The injector's HTTP proxy (design D1 to D7, D11).

``ProxyServer`` listens on ``127.0.0.1:<random port>``, accepts only requests that
carry the per-run secret as their bearer token, and forwards ``POST /v1/messages``
(and ``/count_tokens``) to one fixed upstream with the real token swapped in.

Never in this module: a log line, exception message or response that contains the
real token or the run secret.
"""

from __future__ import annotations

import hmac
import http.client
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import BinaryIO, Callable
from urllib.parse import urlsplit

from .credential import Token

UPSTREAM_HOST = "api.anthropic.com"
HEALTH_PATH = "/_harness/health"
ALLOWED_PATHS = frozenset({"/v1/messages", "/v1/messages/count_tokens"})

MAX_BODY = 32 * 1024 * 1024
MAX_ERROR_BODY = 64 * 1024
UPSTREAM_TIMEOUT = 300.0  # seconds without a byte from upstream (event streams send pings)
CHUNK = 64 * 1024
REDACTED = b"[redacted]"

# Request headers never forwarded: the client's credentials, framing and hop-by-hop headers.
_DROP_REQUEST = frozenset({
    "authorization", "x-api-key", "host", "content-length", "connection", "transfer-encoding",
    "accept-encoding", "keep-alive", "te", "trailer", "upgrade", "expect", "proxy-connection",
})
_DROP_RESPONSE = frozenset({
    "connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "set-cookie",
    "proxy-authenticate", "proxy-authorization", "proxy-connection",
})

_ERRORS = {
    400: ("invalid_request_error", "harness injector: bad request"),
    403: ("permission_error", "harness injector: forbidden"),
    404: ("not_found_error", "harness injector: not found"),
    413: ("request_too_large", "harness injector: request too large"),
    502: ("api_error", "harness injector: upstream unavailable"),
}


def _error_body(status: int) -> bytes:
    kind, message = _ERRORS[status]
    return ('{"type":"error","error":{"type":"%s","message":"%s"}}' % (kind, message)).encode()


@dataclass(frozen=True)
class Upstream:
    """Where requests go. Production uses :func:`anthropic_upstream`; tests point elsewhere."""

    host: str
    port: int = 443
    tls: bool = True
    host_header: str | None = None
    context: ssl.SSLContext | None = None


def anthropic_upstream() -> Upstream:
    return Upstream(UPSTREAM_HOST, 443, True, UPSTREAM_HOST)


@dataclass(frozen=True)
class Activity:
    """Facts about the writer's traffic. S6 decides what they mean (design D11)."""

    requests: int
    denied: int
    upstream_errors: int
    last_request_age_s: float | None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, proxy: "ProxyServer"):
        self.proxy = proxy
        super().__init__(("127.0.0.1", 0), _Handler)

    def handle_error(self, request, client_address):  # never print tracebacks
        pass


class ProxyServer:
    """One proxy for one run. Lower level than :func:`harness.injector.model_injector`."""

    def __init__(self, upstream: Upstream, token: Token, secret: str, *,
                 clock: Callable[[], float] = time.monotonic, max_body: int = MAX_BODY):
        self._upstream = upstream
        self._token = token
        self._secret = secret.encode()
        self._clock = clock
        self._max_body = max_body
        self._lock = threading.Lock()
        self._requests = 0
        self._denied = 0
        self._upstream_errors = 0
        self._last: float | None = None
        self._open: set = set()           # client sockets and upstream connections, closed on stop
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    def __repr__(self) -> str:
        return f"ProxyServer(port={self.port if self._server else None}, token=<redacted>)"

    # -- lifecycle ----------------------------------------------------------------

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("proxy is not started")
        return self._server.server_address[1]

    def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("proxy already started")
        self._server = _Server(self)
        self._thread = threading.Thread(target=self._server.serve_forever, name="model-injector",
                                        kwargs={"poll_interval": 0.1}, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        with self._lock:
            open_things, self._open = list(self._open), set()
        for thing in open_things:
            _close(thing)
        if self._thread is not None:
            self._thread.join(timeout=5)

    # -- counters -----------------------------------------------------------------

    def activity(self) -> Activity:
        with self._lock:
            age = None if self._last is None else max(0.0, self._clock() - self._last)
            return Activity(self._requests, self._denied, self._upstream_errors, age)

    def _count(self, *, request: bool = False, denied: bool = False, error: bool = False) -> None:
        with self._lock:
            if request:
                self._requests += 1
                self._last = self._clock()
            if denied:
                self._denied += 1
            if error:
                self._upstream_errors += 1

    def _track(self, thing) -> None:
        with self._lock:
            self._open.add(thing)

    def _untrack(self, thing) -> None:
        with self._lock:
            self._open.discard(thing)

    # -- checks -------------------------------------------------------------------

    def _authorized(self, headers) -> bool:
        values = headers.get_all("Authorization") or []
        if len(values) != 1:
            return False
        scheme, _, credential = values[0].partition(" ")
        if scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(credential.strip().encode(), self._secret)

    def _scrub_text(self, text: str) -> str:
        real = self._token.reveal()
        return text.replace(real, REDACTED.decode()) if real in text else text

    def _scrub_bytes(self, data: bytes) -> bytes:
        return data.replace(self._token.reveal().encode(), REDACTED)

    # -- forwarding ---------------------------------------------------------------

    def _connect(self) -> http.client.HTTPConnection:
        up = self._upstream
        if up.tls:
            context = up.context or ssl.create_default_context()
            return http.client.HTTPSConnection(up.host, up.port, timeout=UPSTREAM_TIMEOUT, context=context)
        return http.client.HTTPConnection(up.host, up.port, timeout=UPSTREAM_TIMEOUT)

    def _request_headers(self, handler: "_Handler", body_len: int) -> list[tuple[str, str]]:
        headers = [(k, v) for k, v in handler.headers.items()
                   if k.lower() not in _DROP_REQUEST and not k.lower().startswith("proxy-")]
        headers += [("Authorization", f"Bearer {self._token.reveal()}"),
                    ("Host", self._upstream.host_header or self._upstream.host),
                    ("Content-Length", str(body_len)),
                    ("Accept-Encoding", "identity"),
                    ("Connection", "close")]
        return headers


def _close(thing) -> None:
    try:
        if isinstance(thing, socket.socket):
            thing.shutdown(socket.SHUT_RDWR)
        else:
            thing.close()
    except OSError:
        pass


def _read_chunked(rfile: BinaryIO, cap: int) -> bytes | None:
    """Decode a chunked request body; None if it exceeds ``cap`` or is malformed."""
    out = bytearray()
    while True:
        line = rfile.readline(65537)
        try:
            size = int(line.split(b";", 1)[0].strip() or b"x", 16)
        except ValueError:
            return None
        if size == 0:
            while rfile.readline(65537) not in (b"\r\n", b"\n", b""):  # trailers
                pass
            return bytes(out)
        if len(out) + size > cap:
            return None
        chunk = rfile.read(size)
        if len(chunk) != size:
            return None
        out += chunk
        rfile.readline(3)  # the CRLF after the chunk


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def version_string(self) -> str:
        return "harness-injector"

    def log_message(self, *args) -> None:  # no request line may reach a log
        pass

    def setup(self) -> None:
        super().setup()
        self.server.proxy._track(self.request)

    def finish(self) -> None:
        try:
            super().finish()
        except OSError:
            pass
        finally:
            self.server.proxy._untrack(self.request)

    # -- responses ----------------------------------------------------------------

    def _fixed(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _refuse(self, status: int) -> None:
        self.server.proxy._count(denied=True)
        self._fixed(status, _error_body(status))

    # -- entry --------------------------------------------------------------------

    def _dispatch(self) -> None:
        proxy = self.server.proxy
        self.close_connection = True
        try:
            if not proxy._authorized(self.headers):
                return self._refuse(403)
            try:
                split = urlsplit(self.path)
            except ValueError:
                return self._refuse(404)
            path = split.path
            if self.command == "GET" and path == HEALTH_PATH:
                return self._fixed(200, b"ok", "text/plain")
            if self.command != "POST" or path not in ALLOWED_PATHS:
                return self._refuse(404)
            body = self._read_body(proxy._max_body)
            if body is None:
                return
            target = path + (f"?{split.query}" if split.query else "")
            self._forward(proxy, target, body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass  # the client went away

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _dispatch

    def _read_body(self, cap: int) -> bytes | None:
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            body = _read_chunked(self.rfile, cap)
            if body is None:
                self._refuse(413)
            return body
        raw = self.headers.get("Content-Length")
        try:
            length = int(raw) if raw is not None else 0
        except ValueError:
            self._refuse(400)
            return None
        if length < 0:
            self._refuse(400)
            return None
        if length > cap:
            self._refuse(413)
            return None
        body = self.rfile.read(length)
        if len(body) != length:
            self._refuse(400)
            return None
        return body

    # -- forwarding ---------------------------------------------------------------

    def _forward(self, proxy: ProxyServer, target: str, body: bytes) -> None:
        proxy._count(request=True)
        conn = proxy._connect()
        proxy._track(conn)
        sent_headers = False
        try:
            conn.putrequest("POST", target, skip_host=True, skip_accept_encoding=True)
            for key, value in proxy._request_headers(self, len(body)):
                conn.putheader(key, value)
            conn.endheaders(body)
            resp = conn.getresponse()

            if 300 <= resp.status < 400:       # never follow a redirect
                resp.read(0)
                proxy._count(error=True)
                return self._fixed(502, _error_body(502))
            if resp.status >= 400:
                return self._relay_error(proxy, resp)

            self.close_connection = True
            self.send_response(resp.status)
            for key, value in resp.getheaders():
                if key.lower() not in _DROP_RESPONSE and not key.lower().startswith("proxy-"):
                    self.send_header(key, proxy._scrub_text(value))
            self.send_header("Connection", "close")
            self.end_headers()
            sent_headers = True
            while True:
                chunk = resp.read1(CHUNK)      # whatever has arrived: keeps event streams live
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass                                # the client left: the finally closes upstream
        except (OSError, http.client.HTTPException):
            proxy._count(error=True)
            if not sent_headers:
                try:
                    self._fixed(502, _error_body(502))
                except OSError:
                    pass
        finally:
            proxy._untrack(conn)
            _close(conn)

    def _relay_error(self, proxy: ProxyServer, resp: http.client.HTTPResponse) -> None:
        if resp.status >= 500:
            proxy._count(error=True)
        encoding = (resp.getheader("Content-Encoding") or "identity").lower()
        data = resp.read(MAX_ERROR_BODY + 1)
        if encoding != "identity" or len(data) > MAX_ERROR_BODY:
            return self._fixed(502, _error_body(502))  # cannot be scrubbed, so it is not relayed
        data = proxy._scrub_bytes(data)
        self.close_connection = True
        self.send_response(resp.status)
        for key, value in resp.getheaders():
            if key.lower() not in _DROP_RESPONSE and key.lower() not in ("content-length", "content-encoding") \
                    and not key.lower().startswith("proxy-"):
                self.send_header(key, proxy._scrub_text(value))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
