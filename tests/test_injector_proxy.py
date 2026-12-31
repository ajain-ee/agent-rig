"""Spec: model-injector (proxy behaviour). Real sockets on loopback, a fake upstream, no VM."""

from __future__ import annotations

import http.client
import os
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.injector.credential import Token
from harness.injector.proxy import (ALLOWED_PATHS, HEALTH_PATH, UPSTREAM_HOST, ProxyServer,
                                    Upstream, anthropic_upstream)

REAL = "sk-ant-oat01-REALREALREALREAL"
SECRET = "sk-ant-oat01-RUNSECRETRUNSECRET"
OK_JSON = (200, [("Content-Type", "application/json")], b'{"id":"msg_1"}')


@dataclass
class Seen:
    method: str
    path: str
    headers: list
    body: bytes

    def header(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]


class FakeUpstream:
    """An upstream Anthropic stand-in: records every request, replies as scripted."""

    def __init__(self) -> None:
        self.requests: list[Seen] = []
        self.reply = lambda seen: OK_JSON
        self.disconnected = threading.Event()
        up = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                seen = Seen(self.command, self.path, list(self.headers.items()), self.rfile.read(n))
                up.requests.append(seen)
                status, headers, payload = up.reply(seen)
                self.send_response(status)
                for key, value in headers:
                    self.send_header(key, value)
                if isinstance(payload, (bytes, bytearray)):
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    try:
                        for chunk in payload:
                            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                            self.wfile.flush()
                        self.wfile.write(b"0\r\n\r\n")
                    except OSError:
                        up.disconnected.set()
                self.close_connection = True

            do_GET = do_POST = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True, kwargs={"poll_interval": 0.05}).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream():
    up = FakeUpstream()
    yield up
    up.stop()


def make_proxy(up: FakeUpstream, **kw) -> ProxyServer:
    proxy = ProxyServer(Upstream("127.0.0.1", up.port, tls=False, host_header=UPSTREAM_HOST),
                        Token(REAL), SECRET, **kw)
    proxy.start()
    return proxy


@pytest.fixture
def proxy(upstream):
    p = make_proxy(upstream)
    yield p
    p.stop()


def call(proxy: ProxyServer, method="POST", path="/v1/messages", *, headers=None, body=b"{}",
         secret: str | None = SECRET):
    hdrs = dict(headers or {})
    if secret is not None:
        hdrs.setdefault("Authorization", f"Bearer {secret}")
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=10)
    conn.request(method, path, body=body if method == "POST" else None, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    out = (resp.status, resp.getheaders(), data)
    conn.close()
    return out


def raw(proxy: ProxyServer, data: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=10) as s:
        s.sendall(data)
        chunks = []
        while True:
            try:
                piece = s.recv(65536)
            except (socket.timeout, ConnectionResetError):
                break
            if not piece:
                break
            chunks.append(piece)
        return b"".join(chunks)


# -- listener -------------------------------------------------------------------------

def test_listens_on_loopback_only_and_on_a_random_port(proxy):
    assert proxy._server.server_address[0] == "127.0.0.1"
    assert proxy.port > 0


def test_two_proxies_use_different_ports(upstream):
    a, b = make_proxy(upstream), make_proxy(upstream)
    try:
        assert a.port != b.port
    finally:
        a.stop()
        b.stop()


def test_stop_releases_the_port(upstream):
    p = make_proxy(upstream)
    port = p.port
    p.stop()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)


def test_repr_is_redacted(proxy):
    assert REAL not in repr(proxy) and SECRET not in repr(proxy)


# -- secret ---------------------------------------------------------------------------

def test_correct_secret_is_forwarded(proxy, upstream):
    status, _, body = call(proxy)
    assert status == 200 and body == b'{"id":"msg_1"}'
    assert len(upstream.requests) == 1


@pytest.mark.parametrize("headers,secret", [
    ({}, None),                                           # no Authorization
    ({}, "sk-ant-oat01-WRONG"),                           # wrong secret
    ({"Authorization": f"Basic {SECRET}"}, None),         # other scheme
    ({"x-api-key": SECRET}, None),                        # only x-api-key
    ({"Authorization": f"Bearer {SECRET}x"}, None),       # near miss
])
def test_refused_requests_get_a_fixed_403_and_reach_nothing(proxy, upstream, headers, secret):
    status, _, body = call(proxy, headers=headers, secret=secret)
    assert status == 403
    assert upstream.requests == []
    assert proxy.activity().denied == 1
    assert SECRET.encode() not in body


def test_403_body_is_identical_for_every_reason(proxy):
    bodies = {call(proxy, headers=h, secret=s)[2] for h, s in
              [({}, None), ({}, "wrong"), ({"x-api-key": SECRET}, None)]}
    assert len(bodies) == 1


def test_unauthenticated_requests_learn_nothing_about_paths(proxy):
    assert call(proxy, "GET", "/v1/organizations", secret=None)[0] == 403
    assert call(proxy, "POST", "/v1/messages", secret=None)[0] == 403


# -- surface --------------------------------------------------------------------------

@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/organizations"), ("POST", "/api/oauth/profile"), ("GET", "/v1/messages"),
    ("POST", "/v1/messages/batches"), ("POST", "/v1/messages/../models"), ("POST", "/"),
])
def test_other_endpoints_get_404_and_reach_nothing(proxy, upstream, method, path):
    status, _, _ = call(proxy, method, path)
    assert status == 404
    assert upstream.requests == []
    assert proxy.activity().denied == 1


def test_allowed_paths_are_exactly_the_two():
    assert ALLOWED_PATHS == {"/v1/messages", "/v1/messages/count_tokens"}


def test_count_tokens_and_query_string_are_forwarded_verbatim(proxy, upstream):
    assert call(proxy, path="/v1/messages/count_tokens?beta=true")[0] == 200
    assert upstream.requests[0].path == "/v1/messages/count_tokens?beta=true"


def test_oversized_body_gets_413_and_reaches_nothing(upstream):
    p = make_proxy(upstream, max_body=1000)
    try:
        assert call(p, body=b"x" * 1001)[0] == 413
        assert upstream.requests == []
        assert call(p, body=b"x" * 1000)[0] == 200
    finally:
        p.stop()


def test_chunked_request_body_is_decoded_and_forwarded(proxy, upstream):
    reply = raw(proxy, (b"POST /v1/messages HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer "
                        + SECRET.encode() + b"\r\nTransfer-Encoding: chunked\r\n\r\n"
                        b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"))
    assert reply.startswith(b"HTTP/1.1 200")
    assert upstream.requests[0].body == b"hello world"
    assert upstream.requests[0].header("content-length") == ["11"]


def test_oversized_chunked_body_gets_413(upstream):
    p = make_proxy(upstream, max_body=8)
    try:
        reply = raw(p, (b"POST /v1/messages HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + SECRET.encode()
                        + b"\r\nTransfer-Encoding: chunked\r\n\r\n" + b"20\r\n" + b"a" * 32 + b"\r\n0\r\n\r\n"))
        assert reply.startswith(b"HTTP/1.1 413")
        assert upstream.requests == []
    finally:
        p.stop()


# -- upstream pinning and headers -----------------------------------------------------

def test_production_upstream_is_fixed_and_tls_is_verified(proxy):
    up = anthropic_upstream()
    assert (up.host, up.port, up.tls, up.host_header) == (UPSTREAM_HOST, 443, True, UPSTREAM_HOST)
    p = ProxyServer(up, Token(REAL), SECRET)
    conn = p._connect()
    assert isinstance(conn, http.client.HTTPSConnection)
    assert conn._context.verify_mode == ssl.CERT_REQUIRED and conn._context.check_hostname


def test_host_header_and_absolute_form_do_not_choose_the_upstream(proxy, upstream):
    call(proxy, headers={"Host": "evil.example"})
    reply = raw(proxy, (b"POST http://evil.example:9999/v1/messages?x=1 HTTP/1.1\r\nHost: evil.example\r\n"
                        b"Authorization: Bearer " + SECRET.encode() + b"\r\nContent-Length: 2\r\n\r\n{}"))
    assert reply.startswith(b"HTTP/1.1 200")
    assert len(upstream.requests) == 2
    for seen in upstream.requests:
        assert seen.header("host") == [UPSTREAM_HOST]
    assert upstream.requests[1].path == "/v1/messages?x=1"


def test_real_token_replaces_the_fake_and_the_fake_never_reaches_upstream(proxy, upstream):
    call(proxy, body=b'{"model":"m"}')
    seen = upstream.requests[0]
    assert seen.header("authorization") == [f"Bearer {REAL}"]
    assert SECRET not in repr(seen.headers)


def test_client_x_api_key_is_dropped(proxy, upstream):
    call(proxy, headers={"x-api-key": "sk-ant-api03-client"})
    assert upstream.requests[0].header("x-api-key") == []


def test_other_headers_pass_through_and_framing_is_ours(proxy, upstream):
    beta = "oauth-2025-04-20,interleaved-thinking-2025-05-14"
    call(proxy, headers={"anthropic-beta": beta, "anthropic-version": "2023-06-01",
                         "User-Agent": "claude-cli/2.1.358", "Accept-Encoding": "gzip, br",
                         "Proxy-Authorization": "Basic zzz"}, body=b'{"a":1}')
    seen = upstream.requests[0]
    assert seen.header("anthropic-beta") == [beta]
    assert seen.header("anthropic-version") == ["2023-06-01"]
    assert seen.header("user-agent") == ["claude-cli/2.1.358"]
    assert seen.header("accept-encoding") == ["identity"]
    assert seen.header("proxy-authorization") == []
    assert seen.header("content-length") == ["7"]
    assert seen.body == b'{"a":1}'


# -- redirects and failures -----------------------------------------------------------

def test_redirect_is_not_followed(proxy, upstream):
    upstream.reply = lambda seen: (302, [("Location", f"http://127.0.0.1:{upstream.port}/elsewhere")], b"")
    status, _, _ = call(proxy)
    assert status == 502
    assert len(upstream.requests) == 1 and upstream.requests[0].path == "/v1/messages"


def test_upstream_down_gives_a_fixed_502_and_counts_an_error(upstream):
    p = make_proxy(upstream)
    upstream.stop()
    try:
        status, _, body = call(p)
        assert status == 502 and b"upstream unavailable" in body
        assert p.activity().upstream_errors == 1
    finally:
        p.stop()


def test_upstream_5xx_is_relayed_and_counted(proxy, upstream):
    upstream.reply = lambda seen: (529, [("Content-Type", "application/json")], b'{"error":"overloaded"}')
    status, _, body = call(proxy)
    assert status == 529 and body == b'{"error":"overloaded"}'
    assert proxy.activity().upstream_errors == 1


def test_set_cookie_and_hop_by_hop_headers_are_dropped_from_responses(proxy, upstream):
    upstream.reply = lambda seen: (200, [("Set-Cookie", "a=b"), ("Keep-Alive", "timeout=5"),
                                         ("X-Request-Id", "r1")], b"{}")
    _, headers, _ = call(proxy)
    names = {k.lower() for k, _ in headers}
    assert "set-cookie" not in names and "keep-alive" not in names
    assert "x-request-id" in names


# -- the real token never comes back ---------------------------------------------------

def test_token_reflected_in_an_error_body_is_scrubbed(proxy, upstream):
    upstream.reply = lambda seen: (401, [("Content-Type", "application/json")],
                                   b'{"error":"bad Bearer ' + REAL.encode() + b'"}')
    status, _, body = call(proxy)
    assert status == 401
    assert REAL.encode() not in body and b"[redacted]" in body


def test_token_reflected_in_response_headers_is_scrubbed(proxy, upstream):
    upstream.reply = lambda seen: (200, [("X-Echo", f"Bearer {REAL}")], b"{}")
    _, headers, _ = call(proxy)
    assert REAL not in repr(headers)
    assert dict(headers)["X-Echo"] == "Bearer [redacted]"


def test_compressed_or_huge_error_bodies_are_not_relayed(proxy, upstream):
    upstream.reply = lambda seen: (400, [("Content-Encoding", "gzip")], b"\x1f\x8b" + REAL.encode())
    status, _, body = call(proxy)
    assert status == 502 and REAL.encode() not in body
    upstream.reply = lambda seen: (500, [], b"x" * (64 * 1024 + 1))
    assert call(proxy)[0] == 502


# -- streaming ------------------------------------------------------------------------

def test_stream_reaches_the_client_before_the_upstream_finishes(proxy, upstream):
    go = threading.Event()

    def events():
        yield b"event: ping\n\n"
        assert go.wait(10)
        yield b"event: message_stop\n\n"

    upstream.reply = lambda seen: (200, [("Content-Type", "text/event-stream")], events())
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=10)
    conn.request("POST", "/v1/messages", body=b"{}", headers={"Authorization": f"Bearer {SECRET}"})
    resp = conn.getresponse()
    assert resp.status == 200
    assert resp.getheader("Content-Length") is None
    first = resp.read1(65536)
    assert first == b"event: ping\n\n"          # arrived while the upstream is still open
    assert not go.is_set()
    go.set()
    rest = b""
    while chunk := resp.read1(65536):
        rest += chunk
    assert rest == b"event: message_stop\n\n"
    conn.close()


def test_many_slow_chunks_arrive_incrementally(proxy, upstream):
    def drip():
        for i in range(20):
            time.sleep(0.05)
            yield b"data: %d\n\n" % i

    upstream.reply = lambda seen: (200, [("Content-Type", "text/event-stream")], drip())
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=10)
    conn.request("POST", "/v1/messages", body=b"{}", headers={"Authorization": f"Bearer {SECRET}"})
    resp = conn.getresponse()
    stamps, data = [], b""
    while chunk := resp.read1(65536):
        stamps.append(time.monotonic())
        data += chunk
    assert data == b"".join(b"data: %d\n\n" % i for i in range(20))
    assert stamps[-1] - stamps[0] > 0.5 and len(stamps) >= 10   # spread over time, not one burst
    conn.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_SLOW_TESTS"), reason="set HARNESS_SLOW_TESTS=1 (runs ~3 minutes)")
def test_a_three_minute_stream_stays_open_and_complete(proxy, upstream):
    def drip():
        for i in range(36):
            time.sleep(5)
            yield b"event: ping\n\n"

    upstream.reply = lambda seen: (200, [("Content-Type", "text/event-stream")], drip())
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=30)
    conn.request("POST", "/v1/messages", body=b"{}", headers={"Authorization": f"Bearer {SECRET}"})
    resp = conn.getresponse()
    assert resp.read() == b"event: ping\n\n" * 36
    conn.close()


def test_client_disconnect_mid_stream_closes_upstream_and_keeps_serving(proxy, upstream):
    def endless():
        while True:
            time.sleep(0.02)
            yield b"data: x\n\n"

    upstream.reply = lambda seen: (200, [("Content-Type", "text/event-stream")], endless())
    conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=10)
    conn.request("POST", "/v1/messages", body=b"{}", headers={"Authorization": f"Bearer {SECRET}"})
    resp = conn.getresponse()
    assert resp.read1(1024).startswith(b"data:")
    resp.close()    # the response holds the socket open until it is closed too
    conn.close()
    assert upstream.disconnected.wait(10), "the upstream connection was not closed"
    upstream.reply = lambda seen: OK_JSON
    assert call(proxy)[0] == 200


def test_stop_closes_open_streams(upstream):
    p = make_proxy(upstream)
    started = threading.Event()

    def endless():
        started.set()
        while True:
            time.sleep(0.02)
            yield b"data: x\n\n"

    upstream.reply = lambda seen: (200, [("Content-Type", "text/event-stream")], endless())
    conn = http.client.HTTPConnection("127.0.0.1", p.port, timeout=10)
    conn.request("POST", "/v1/messages", body=b"{}", headers={"Authorization": f"Bearer {SECRET}"})
    resp = conn.getresponse()
    resp.read1(1024)
    p.stop()
    deadline = time.monotonic() + 10
    with pytest.raises((http.client.IncompleteRead, ConnectionError, OSError)):
        while time.monotonic() < deadline:
            if not resp.read1(1024):
                raise OSError("stream ended")
    assert upstream.disconnected.wait(10)


# -- health and activity --------------------------------------------------------------

def test_health_is_local_needs_the_secret_and_is_not_model_traffic(proxy, upstream):
    assert call(proxy, "GET", HEALTH_PATH, secret=None)[0] == 403
    status, _, body = call(proxy, "GET", HEALTH_PATH)
    assert status == 200 and body == b"ok"
    assert upstream.requests == []
    act = proxy.activity()
    assert act.requests == 0 and act.last_request_age_s is None


def test_activity_counts_requests_denials_and_age(upstream):
    now = [100.0]
    p = make_proxy(upstream, clock=lambda: now[0])
    try:
        assert p.activity().last_request_age_s is None
        call(p)
        now[0] = 220.0
        call(p, secret="wrong")
        act = p.activity()
        assert (act.requests, act.denied, act.upstream_errors) == (1, 1, 0)
        assert act.last_request_age_s == pytest.approx(120.0)
    finally:
        p.stop()


def test_retry_burst_shows_in_the_counters(proxy, upstream):
    upstream.reply = lambda seen: (401, [("Content-Type", "application/json")], b'{"type":"error"}')
    for _ in range(5):
        assert call(proxy)[0] == 401
    act = proxy.activity()
    assert act.requests == 5 and act.denied == 0


def test_activity_is_safe_to_read_while_requests_arrive(proxy):
    def worker():
        for _ in range(20):
            call(proxy)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in threads]
    snapshots = [proxy.activity().requests for _ in range(50)]
    [t.join() for t in threads]
    assert snapshots == sorted(snapshots) and proxy.activity().requests == 80
