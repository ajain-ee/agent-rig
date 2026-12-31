"""Spec: model-injector (lifecycle, probe, activity, writer environment)."""

from __future__ import annotations

import http.client
import inspect
import socket
import urllib.error
import urllib.request

import pytest

from harness import injector
from harness.injector import InjectorUnreachable, ModelInjector, model_injector, serve
from harness.injector.credential import Token
from harness.injector.proxy import ProxyServer, Upstream, anthropic_upstream
from harness.runstore import EVENTS
from harness.sandbox.base import ExecResult, SandboxError, SandboxHandle
from harness.verdict.types import RunState

from test_injector_proxy import REAL, FakeUpstream, call  # noqa: F401  (fixtures reused below)

HANDLE = SandboxHandle("harness-t-writer", "boot")


class RunLog:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def log(self, event, **fields):
        assert event in EVENTS, event
        self.events.append((event, fields))

    def names(self):
        return [e for e, _ in self.events]


class VmAdapter:
    """Plays the VM: runs the probe's curl against the live proxy, or fails like the sbx proxy."""

    def __init__(self, *, rule_present: bool = True, raises: Exception | None = None,
                 state=RunState.EXITED, exit_code=0):
        self.rule_present, self.raises, self.state, self.exit_code = rule_present, raises, state, exit_code
        self.commands: list[list[str]] = []

    def exec(self, handle, command, *, timeout, **kw):
        self.commands.append(list(command))
        if self.raises:
            raise self.raises
        header = command[command.index("-H") + 1]
        url = command[-1].replace("host.docker.internal", "127.0.0.1")
        if not self.rule_present:
            return ExecResult(self.exit_code, self.state, 0.1, stdout=b"403")
        req = urllib.request.Request(url, headers={"Authorization": header.split(": ", 1)[1]})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        return ExecResult(self.exit_code, self.state, 0.1, stdout=str(code).encode())


@pytest.fixture
def upstream():
    up = FakeUpstream()
    yield up
    up.stop()


def fake_proxy(upstream, secret="sk-ant-oat01-SECRETSECRET", **kw):
    return ProxyServer(Upstream("127.0.0.1", upstream.port, tls=False, host_header="api.anthropic.com"),
                       Token(REAL), secret, **kw), secret


# -- factory ---------------------------------------------------------------------------

def test_public_factory_has_no_upstream_parameter():
    params = set(inspect.signature(model_injector).parameters)
    assert params == {"token", "runlog", "clock", "loader"}
    assert not [p for p in params if any(w in p for w in ("upstream", "host", "url", "port", "endpoint"))]


def test_factory_hardcodes_the_anthropic_upstream():
    with model_injector(Token(REAL)) as inj:
        assert inj._proxy._upstream == anthropic_upstream()
        assert inj._proxy._upstream.host == "api.anthropic.com"


def test_factory_loads_the_token_when_none_is_given():
    calls = []
    with model_injector(loader=lambda: (calls.append(1) or Token(REAL), "file")) as inj:
        assert calls == [1] and inj.port > 0


# -- shape -----------------------------------------------------------------------------

def test_rule_url_and_environment(upstream):
    proxy, secret = fake_proxy(upstream)
    with serve(proxy, secret) as inj:
        assert inj.network_rule == f"localhost:{inj.port}"
        assert inj.base_url == f"http://host.docker.internal:{inj.port}"
        env = inj.writer_env()
        assert env == {"ANTHROPIC_BASE_URL": inj.base_url, "CLAUDE_CODE_OAUTH_TOKEN": secret}
        assert REAL not in repr(env)


def test_generated_secrets_are_token_shaped_and_unique():
    with model_injector(Token(REAL)) as a, model_injector(Token(REAL)) as b:
        sa, sb = a.writer_env()["CLAUDE_CODE_OAUTH_TOKEN"], b.writer_env()["CLAUDE_CODE_OAUTH_TOKEN"]
        assert sa.startswith("sk-ant-oat01-") and sa != sb and len(sa) > 40
        assert a.port != b.port


def test_repr_never_shows_secret_or_token(upstream):
    proxy, secret = fake_proxy(upstream)
    with serve(proxy, secret) as inj:
        assert secret not in repr(inj) and REAL not in repr(inj)


# -- lifecycle -------------------------------------------------------------------------

def test_stopped_after_the_block_and_events_logged(upstream):
    proxy, secret = fake_proxy(upstream)
    log = RunLog()
    with serve(proxy, secret, log) as inj:
        port = inj.port
        call(proxy, secret=secret)
    assert log.names() == ["injector.started", "injector.stopped"]
    assert log.events[0][1] == {"port": port}
    assert log.events[1][1] == {"port": port, "requests": 1, "denied": 0, "upstream_errors": 0}
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)


def test_stopped_even_when_the_block_raises(upstream):
    proxy, secret = fake_proxy(upstream)
    log = RunLog()
    with pytest.raises(RuntimeError, match="boom"):
        with serve(proxy, secret, log) as inj:
            port = inj.port
            raise RuntimeError("boom")
    assert log.names()[-1] == "injector.stopped"
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)


def test_two_injectors_run_in_parallel(upstream):
    p1, s1 = fake_proxy(upstream, "sk-ant-oat01-ONE")
    p2, s2 = fake_proxy(upstream, "sk-ant-oat01-TWO")
    with serve(p1, s1) as a, serve(p2, s2) as b:
        assert a.port != b.port
        assert call(p1, secret=s1)[0] == 200
        assert call(p2, secret=s1)[0] == 403     # one run's secret does not open the other


def test_no_process_outlives_the_orchestrator():
    import threading
    before = {t.name for t in threading.enumerate()}
    with model_injector(Token(REAL)):
        assert "model-injector" in {t.name for t in threading.enumerate()}
    assert {t.name for t in threading.enumerate()} == before   # a thread, not a child process


# -- probe -----------------------------------------------------------------------------

def test_probe_succeeds_without_contacting_upstream(upstream):
    proxy, secret = fake_proxy(upstream)
    log, vm = RunLog(), VmAdapter()
    with serve(proxy, secret, log) as inj:
        port = inj.port
        inj.probe(vm, HANDLE)
        assert upstream.requests == []
        assert inj.activity().requests == 0
    cmd = vm.commands[0]
    assert cmd[0] == "curl" and cmd[-1] == f"http://host.docker.internal:{port}/_harness/health"
    assert ("injector.probe", {"ok": True, "port": port}) in log.events


def test_probe_fails_when_the_rule_is_missing(upstream):
    proxy, secret = fake_proxy(upstream)
    log = RunLog()
    with serve(proxy, secret, log) as inj:
        with pytest.raises(InjectorUnreachable, match=f"port {inj.port}"):
            inj.probe(VmAdapter(rule_present=False), HANDLE)
    probe_events = [f for e, f in log.events if e == "injector.probe"]
    assert probe_events[0]["ok"] is False and "403" in probe_events[0]["detail"]


@pytest.mark.parametrize("adapter", [
    VmAdapter(state=RunState.TIMED_OUT, exit_code=None),
    VmAdapter(state=RunState.SANDBOX_DIED, exit_code=None),
    VmAdapter(exit_code=7),
    VmAdapter(raises=SandboxError("sbx failed")),
])
def test_probe_failures_raise_injector_unreachable(upstream, adapter):
    proxy, secret = fake_proxy(upstream)
    with serve(proxy, secret) as inj:
        with pytest.raises(InjectorUnreachable):
            inj.probe(adapter, HANDLE)


def test_probe_with_a_wrong_secret_is_refused(upstream):
    proxy, secret = fake_proxy(upstream)
    with serve(proxy, secret) as inj:
        inj._secret = "sk-ant-oat01-NOTTHESECRET"
        with pytest.raises(InjectorUnreachable, match="403"):
            inj.probe(VmAdapter(), HANDLE)


def test_injector_unreachable_is_a_sandbox_error():
    assert issubclass(InjectorUnreachable, SandboxError)


# -- activity --------------------------------------------------------------------------

def test_activity_reflects_traffic_with_an_injectable_clock(upstream):
    now = [10.0]
    proxy, secret = fake_proxy(upstream, clock=lambda: now[0])
    with serve(proxy, secret) as inj:
        assert inj.activity().last_request_age_s is None
        assert call(proxy, secret=secret)[0] == 200
        now[0] = 130.0
        act = inj.activity()
        assert act.requests == 1 and act.last_request_age_s == pytest.approx(120.0)


# -- nothing sensitive in events or output --------------------------------------------

def test_events_and_text_never_contain_the_token_or_secret(upstream):
    proxy, secret = fake_proxy(upstream)
    log, seen_text = RunLog(), []
    upstream.reply = lambda seen: (401, [("Content-Type", "application/json")], b'{"e":"' + REAL.encode() + b'"}')
    with serve(proxy, secret, log) as inj:
        call(proxy, secret=secret)                 # an upstream failure that reflects the token
        call(proxy, secret="wrong")                # a denial
        call(proxy, "GET", "/v1/organizations", secret=secret)
        with pytest.raises(InjectorUnreachable) as exc:
            inj.probe(VmAdapter(rule_present=False), HANDLE)
        seen_text += [repr(inj), str(exc.value), repr(inj.activity())]
    blob = repr(log.events) + "".join(seen_text)
    assert REAL not in blob and secret not in blob
    stopped = [f for e, f in log.events if e == "injector.stopped"][0]
    assert stopped["requests"] == 1 and stopped["denied"] == 2


def test_new_events_are_registered():
    assert {"injector.started", "injector.stopped", "injector.probe"} <= EVENTS


def test_module_exports():
    assert set(injector.__all__) >= {"model_injector", "ModelInjector", "InjectorUnreachable", "Activity"}
    assert isinstance(ModelInjector, type)
