"""Spec: check-execution (run_state from facts, in-VM timeout, bounded output)."""

import pytest

from fakesbx import Behave, FakeSbx
from harness.sandbox import ProcResult, SandboxHandle
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner
from harness.verdict.types import RunState

NAME = "harness-20261226T063000Z-ab12cd34-verifier-1"
LIMIT = 100.0


@pytest.fixture
def world():
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create(NAME)
    return fake, adapter, handle


def run(adapter, handle, **kw):
    return adapter.exec(handle, ["pytest", "-q"], timeout=kw.pop("timeout", LIMIT), kill_grace=5, **kw)


# -- result shape ---------------------------------------------------------------------

def test_normal_exit_keeps_streams_separate(world):
    fake, adapter, handle = world
    fake.then(Behave(rc=3, out=b"to-out", err=b"to-err", seconds=2))
    r = run(adapter, handle)
    assert (r.exit_code, r.run_state) == (3, RunState.EXITED)
    assert (r.stdout, r.stderr) == (b"to-out", b"to-err")
    assert r.duration == 2 and not r.truncated


def test_command_is_wrapped_in_the_in_vm_timeout(world):
    fake, adapter, handle = world
    adapter.exec(handle, ["sh", "-c", "pytest"], timeout=2.5, kill_grace=3, env={"A": "1"}, workdir="/w")
    call = [c for c in fake.calls if "timeout" in c][-1]
    assert call[call.index("--") + 1:] == ["timeout", "-k", "3", "2.5", "sh", "-c", "pytest"]
    assert "-e" in call[:call.index(NAME)] and "-w" in call[:call.index(NAME)]


@pytest.mark.parametrize("bad", [dict(timeout=0), dict(timeout=-1)])
def test_bad_limits_refused(world, bad):
    _, adapter, handle = world
    with pytest.raises(ValueError):
        adapter.exec(handle, ["true"], **bad)


def test_empty_command_refused(world):
    _, adapter, handle = world
    with pytest.raises(ValueError):
        adapter.exec(handle, [], timeout=5)


# -- exit codes that collide with sbx and timeout(1) ----------------------------------

@pytest.mark.parametrize("code", [125, 127, 126, 1, 2])
def test_inner_exit_codes_are_plain_exits_when_the_vm_is_fine(world, code):
    fake, adapter, handle = world
    fake.then(Behave(rc=code, seconds=1))
    r = run(adapter, handle)
    assert (r.exit_code, r.run_state) == (code, RunState.EXITED)


@pytest.mark.parametrize("code", [124, 137])
def test_early_124_or_137_is_not_a_timeout(world, code):
    fake, adapter, handle = world
    fake.then(Behave(rc=code, seconds=LIMIT - 1))
    r = run(adapter, handle)
    assert (r.exit_code, r.run_state) == (code, RunState.EXITED)


@pytest.mark.parametrize("code", [124, 137])
def test_genuine_timeout(world, code):
    fake, adapter, handle = world
    fake.then(Behave(rc=code, seconds=LIMIT + 0.5))
    r = run(adapter, handle)
    assert r.run_state is RunState.TIMED_OUT and r.exit_code == code


def test_other_codes_after_the_limit_are_not_timeouts(world):
    fake, adapter, handle = world
    fake.then(Behave(rc=1, seconds=LIMIT + 50))
    assert run(adapter, handle).run_state is RunState.EXITED


# -- the VM dies or restarts ----------------------------------------------------------

def test_stop_mid_run_is_sandbox_died_even_though_exit_is_143(world):
    fake, adapter, handle = world
    fake.then(Behave(rc=143, seconds=3, effect=lambda vm: setattr(vm, "state", "stopped")))
    r = run(adapter, handle)
    assert r.run_state is RunState.SANDBOX_DIED and r.exit_code is None
    assert "restarted" in r.reason


def test_removed_mid_run_is_sandbox_died(world):
    fake, adapter, handle = world
    fake.then(Behave(rc=143, seconds=3, effect=lambda vm: fake.vms.pop(NAME)))
    r = run(adapter, handle)
    assert r.run_state is RunState.SANDBOX_DIED


def test_probe_failure_after_the_run_is_sandbox_died(world):
    fake, adapter, handle = world
    fake.then(Behave(rc=0, effect=lambda vm: setattr(fake, "probe_failures", 1)))
    r = run(adapter, handle)
    assert r.run_state is RunState.SANDBOX_DIED and "after" in r.reason


def test_probe_failure_before_the_run_does_not_run_the_command(world):
    fake, adapter, handle = world
    fake.probe_failures = 1
    r = run(adapter, handle)
    assert r.run_state is RunState.SANDBOX_DIED and "before" in r.reason
    assert not [c for c in fake.calls if "timeout" in c]


def test_no_exec_on_a_vm_restarted_between_runs(world):
    fake, adapter, handle = world
    fake.vms[NAME].state = "stopped"          # next sbx exec silently restarts it
    r = run(adapter, handle)
    assert r.run_state is RunState.SANDBOX_DIED and "not run" in r.reason
    assert not [c for c in fake.calls if "timeout" in c]


def test_inner_exit_125_while_the_vm_vanished_is_sandbox_died(world):
    fake, adapter, handle = world
    fake.then(Behave(rc=125, effect=lambda vm: fake.vms.pop(NAME)))
    assert run(adapter, handle).run_state is RunState.SANDBOX_DIED


# -- hung client backstop -------------------------------------------------------------

def test_hung_client_is_killed_and_the_vm_stopped(world):
    fake, adapter, handle = world
    fake.then(Behave(hang=True, out=b"partial"))
    r = run(adapter, handle)
    assert r.run_state is RunState.TIMED_OUT and r.exit_code is None
    assert r.stdout == b"partial" and "host deadline" in r.reason
    assert fake.vms[NAME].state == "stopped"
    assert fake.commands("stop")
    # the VM is now stopped: any further exec is refused, not run on a rebooted VM
    assert run(adapter, handle).run_state is RunState.SANDBOX_DIED


def test_host_deadline_is_limit_plus_grace_plus_slack(world):
    fake, adapter, handle = world
    seen = {}
    real = fake.run

    def spy(argv, **kw):
        if "timeout" in argv:
            seen["timeout"] = kw["timeout"]
        return real(argv, **kw)

    fake.run = spy
    run(adapter, handle)
    assert seen["timeout"] == LIMIT + 5 + 10


# -- stdin ----------------------------------------------------------------------------

def test_stdin_is_passed_with_dash_i(world):
    fake, adapter, handle = world
    seen = {}
    real = fake.run

    def spy(argv, **kw):
        if "timeout" in argv:
            seen.update(argv=argv, input=kw["input"])
        return real(argv, **kw)

    fake.run = spy
    adapter.exec(handle, ["sh"], timeout=5, stdin=b"echo hi")
    assert "-i" in seen["argv"] and seen["input"] == b"echo hi"


# -- the real runner: bounded output and separate streams -----------------------------

def test_real_runner_separates_streams_and_returns_code():
    r = SubprocessRunner().run(["sh", "-c", "echo out; echo err >&2; exit 3"])
    assert (r.returncode, r.stdout, r.stderr, r.truncated, r.timed_out) == (3, b"out\n", b"err\n", False, False)


def test_real_runner_caps_output_and_still_finishes():
    r = SubprocessRunner().run(["sh", "-c", "head -c 3000000 /dev/zero"], max_bytes=1000, timeout=30)
    assert len(r.stdout) == 1000 and r.truncated and r.returncode == 0


def test_real_runner_kills_on_deadline():
    r = SubprocessRunner().run(["sleep", "30"], timeout=0.3)
    assert r.timed_out and r.returncode is None


def test_real_runner_feeds_stdin():
    r = SubprocessRunner().run(["cat"], input=b"hello", timeout=10)
    assert r.stdout == b"hello"


def test_real_runner_reports_a_missing_binary():
    from harness.sandbox import SandboxError
    with pytest.raises(SandboxError, match="cannot run"):
        SubprocessRunner().run(["/no/such/sbx"])
