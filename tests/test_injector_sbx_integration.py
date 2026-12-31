"""Real-VM tests for the model injector (design D10, D15). Opt in: HARNESS_SBX_TESTS=1.

They use a `claude` VM, a local fake upstream and a SENTINEL token (never a real credential),
except the last real-token test, which skips unless a token is stored.
"""

from __future__ import annotations

import secrets
import threading
import time

import pytest

from harness.injector import InjectorUnreachable, serve
from harness.injector.credential import CredentialError, Token, load_token
from harness.injector.proxy import ProxyServer, Upstream
from harness.sandbox import sandbox_session
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner
from harness.verdict.types import RunState

from test_injector_proxy import FakeUpstream

pytestmark = pytest.mark.sbx

PREFIX = "harness-itest-"
SENTINEL = "sk-ant-oat01-SENTINELREALTOKEN0123456789abcdef"


def vm_name(role: str) -> str:
    return f"{PREFIX}{secrets.token_hex(4)}-{role}"


def bracketed(text: str) -> str:
    """A grep pattern that matches ``text`` but not its own command line."""
    return text[:-1] + "[" + text[-1] + "]"


@pytest.fixture(scope="module")
def adapter():
    return SbxAdapter(SubprocessRunner())


@pytest.fixture
def fake_upstream():
    up = FakeUpstream()
    yield up
    up.stop()


def sentinel_injector(up: FakeUpstream):
    secret = "sk-ant-oat01-" + secrets.token_urlsafe(24)
    proxy = ProxyServer(Upstream("127.0.0.1", up.port, tls=False, host_header="api.anthropic.com"),
                        Token(SENTINEL), secret)
    return serve(proxy, secret)


def sh(adapter, handle, script, timeout=120.0):
    return adapter.exec(handle, ["sh", "-c", script], timeout=timeout)


# -- 8.1 probe ------------------------------------------------------------------------

def test_probe_fails_without_the_rule_and_passes_with_it(adapter, fake_upstream):
    with sentinel_injector(fake_upstream) as inj:
        with sandbox_session(adapter, vm_name("probe"), agent="claude") as handle:
            with pytest.raises(InjectorUnreachable):
                inj.probe(adapter, handle, timeout=10)
            adapter.allow_network(handle, [inj.network_rule])
            inj.probe(adapter, handle, timeout=20)
        assert fake_upstream.requests == []          # the probe never reaches the upstream
        assert inj.activity().requests == 0


# -- 8.2 no-leak scan -----------------------------------------------------------------

def test_the_real_token_is_not_in_the_vm_after_a_call_through_the_injector(adapter, fake_upstream):
    pattern = bracketed(SENTINEL)

    def reply(seen):
        time.sleep(6)                                # keep `claude` alive so the sampler sees its process
        return (401, [("Content-Type", "application/json")],
                b'{"type":"error","error":{"type":"authentication_error","message":"bad ' + SENTINEL.encode() + b'"}}')

    fake_upstream.reply = reply
    with sentinel_injector(fake_upstream) as inj:
        with sandbox_session(adapter, vm_name("leak"), network_allow=[inj.network_rule], agent="claude") as handle:
            inj.probe(adapter, handle, timeout=20)

            # positive control: the scanner must find a planted sentinel, or a pass means nothing
            sh(adapter, handle, f"echo {SENTINEL} > /tmp/planted")
            planted = sh(adapter, handle, f'grep -rla -e "{pattern}" /tmp 2>/dev/null; true').stdout_text
            assert "/tmp/planted" in planted, "the scan cannot see a planted token"
            sh(adapter, handle, "rm -f /tmp/planted")

            fake = inj.writer_env()["CLAUDE_CODE_OAUTH_TOKEN"]
            sampled: list[str] = []
            sampler = threading.Thread(target=lambda: sampled.append(sh(
                adapter, handle,
                'n=0; m=0; for i in $(seq 1 40); do '
                'all=$(cat /proc/[0-9]*/environ /proc/[0-9]*/cmdline 2>/dev/null | tr "\\0" "\\n"); '
                f'c=$(echo "$all" | grep -c -e "{pattern}"); d=$(echo "$all" | grep -c -e "{bracketed(fake)}"); '
                'n=$((n+c)); m=$((m+d)); sleep 0.5; done; echo $n $m').stdout_text.strip()))
            sampler.start()
            result = adapter.exec(
                handle, ["claude", "-p", "hi", "--setting-sources", "", "--model", "claude-haiku-4-5",
                         "--max-turns", "1"], timeout=120, env=inj.writer_env(), workdir="/tmp")
            sampler.join(timeout=60)

            assert fake_upstream.requests, "claude never reached the injector"
            assert fake_upstream.requests[0].header("authorization") == [f"Bearer {SENTINEL}"]   # substitution happened
            assert inj.activity().requests >= 1

            # nothing the VM can see contains the real token
            assert SENTINEL not in result.stdout_text + result.stderr_text       # the reflected copy was scrubbed
            real_hits, fake_hits = (int(x) for x in sampled[0].split())
            assert fake_hits > 0, "the sampler never saw claude's environment, so it proves nothing"
            assert real_hits == 0, f"the real token was visible in a process ({real_hits} times)"
            env_dump = sh(adapter, handle, "env").stdout_text
            assert pattern.replace("[", "").replace("]", "") not in env_dump
            files = sh(adapter, handle,
                       f'grep -rla -e "{pattern}" /home /tmp /var /etc /run /root 2>/dev/null; true').stdout_text
            assert files.strip() == "", f"the real token is on the VM's disk: {files}"


# -- 8.3 real canary (needs a stored subscription token and makes real, paid calls) ----

# conftest points HARNESS_HOME at a temp dir for every test; an empty env means the real ~/.harness.
REAL_HOME_ENV: dict[str, str] = {}


def _real_token_available() -> bool:
    try:
        load_token(env=REAL_HOME_ENV)
    except CredentialError:
        return False
    return True


@pytest.mark.skipif(not _real_token_available(), reason="no subscription token stored (see `harness setup`)")
def test_real_canary_with_a_stored_token():
    from harness.sandbox.setup import REGISTRY, SetupContext, Status, run_checks
    wanted = {"sbx", "daemon", "virtualization", "login", "deny-all", "credential", "model-canary"}
    ctx = SetupContext(token_loader=lambda: load_token(env=REAL_HOME_ENV))
    results = {c.name: r for c, r in run_checks(ctx, [c for c in REGISTRY if c.name in wanted])}
    assert results["credential"].status is Status.PASS, results["credential"]
    assert results["model-canary"].status in (Status.PASS, Status.WARN), results["model-canary"]


def test_no_itest_vm_is_left_behind(adapter):
    assert adapter.list_names(PREFIX) == []
