"""Spec: writer-vm-reattach. A writer VM that idled and restarted between sessions (fake `sbx`, scripted loop)."""

import pytest

from conftest import git
from fakeinj import FakeInjector
from fakesbx import Behave, FakeSbx
from harness import runstore
from harness.injector import InjectorUnreachable
from harness.policy import Policy, Source
from harness.sandbox import SandboxError
from harness.sandbox.base import SandboxHandle
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import RunState
from harness.writer.vm import WriterSetupError, WriterVM, ensure_ready, writer_vm

from test_loop import Env, green, ok, red  # noqa: F401  (scripted-loop helpers)

REG = ("pypi.org", "files.pythonhosted.org")


def make():
    events = []
    fake = FakeSbx()
    return fake, SbxAdapter(fake, clock=fake.clock, on_event=lambda e, **f: events.append((e, f))), events


def idle_restart(fake, name):
    """What `sbx` does: the idle VM stops; the next exec starts it with a new boot id."""
    fake.vms[name].state = "stopped"


# -- adapter ---------------------------------------------------------------------------------------------

def test_unchanged_boot_id_returns_the_same_handle_and_no_event():
    fake, adapter, events = make()
    h = adapter.create("harness-20261226T063000Z-ab12cd34-writer")
    events.clear()
    assert adapter.reattach(h) is h and events == []


def test_a_changed_boot_id_returns_a_new_handle_and_logs_it():
    fake, adapter, events = make()
    h = adapter.create("harness-20261226T063000Z-ab12cd34-writer")
    idle_restart(fake, h.name)
    new = adapter.reattach(h)
    assert new.name == h.name and new.boot_id != h.boot_id and new.boot_id == fake.vms[h.name].boot_id
    assert ("sandbox.reattached", {"name": h.name, "old_boot_id": h.boot_id, "boot_id": new.boot_id}) in events


def test_exec_with_the_old_handle_is_still_sandbox_died():
    fake, adapter, _ = make()
    h = adapter.create("harness-20261226T063000Z-ab12cd34-writer")
    idle_restart(fake, h.name)
    res = adapter.exec(h, ["true"], timeout=5)
    assert res.run_state is RunState.SANDBOX_DIED and "restarted before the run" in res.reason
    new = adapter.reattach(h)
    assert adapter.exec(new, ["true"], timeout=5).run_state is RunState.EXITED


def test_a_missing_vm_or_unreadable_boot_id_raises():
    fake, adapter, _ = make()
    with pytest.raises(SandboxError):
        adapter.reattach(SandboxHandle("harness-20261226T063000Z-ab12cd34-gone", "x"))
    h = adapter.create("harness-20261226T063000Z-ab12cd34-writer")
    fake.probe_failures = 1
    with pytest.raises(SandboxError, match="cannot read the boot id"):
        adapter.reattach(h)


# -- ensure_ready -----------------------------------------------------------------------------------------

@pytest.fixture
def vmenv():
    fake, adapter, events = make()
    h = adapter.create("harness-20261226T063000Z-ab12cd34-writer")
    fake.vms[h.name].allows.append("localhost:5555")
    return fake, adapter, WriterVM(h, "b" * 40), FakeInjector(), events


def test_no_restart_runs_no_probe_and_no_reachability_check(vmenv):
    fake, adapter, vm, inj, _ = vmenv
    before = len(fake.calls)
    assert ensure_ready(adapter, vm, inj, REG) is vm
    assert inj.probes == [] and not any("curl" in " ".join(c) for c in fake.calls[before:])


def test_an_idle_restart_is_accepted_after_the_injector_and_the_closed_hosts_are_checked(vmenv):
    fake, adapter, vm, inj, _ = vmenv
    idle_restart(fake, vm.handle.name)
    logged = []
    new = ensure_ready(adapter, vm, inj, REG, lambda e, **f: logged.append((e, f)))
    assert new.handle.boot_id == fake.vms[vm.handle.name].boot_id != vm.handle.boot_id
    assert new.baseline_sha == vm.baseline_sha and new.workdir == vm.workdir
    assert inj.probes == [new.handle.boot_id]
    assert logged[0][0] == "writer.reattached" and logged[0][1]["hosts_checked"] == list(REG)
    assert adapter.exec(new.handle, ["true"], timeout=5).run_state is RunState.EXITED


def test_a_lost_injector_rule_is_refused(vmenv):
    fake, adapter, vm, _, _ = vmenv
    idle_restart(fake, vm.handle.name)
    with pytest.raises(InjectorUnreachable):
        ensure_ready(adapter, vm, FakeInjector(fail_probe=True), REG)


def test_a_reopened_install_window_is_refused_and_names_the_host(vmenv):
    fake, adapter, vm, inj, _ = vmenv
    fake.vms[vm.handle.name].allows.append("files.pythonhosted.org")
    idle_restart(fake, vm.handle.name)
    with pytest.raises(WriterSetupError, match="files.pythonhosted.org is reachable"):
        ensure_ready(adapter, vm, inj, REG)


def test_with_no_registries_only_the_injector_is_checked(vmenv):
    fake, adapter, vm, inj, _ = vmenv
    idle_restart(fake, vm.handle.name)
    new = ensure_ready(adapter, vm, inj, ())
    assert inj.probes == [new.handle.boot_id]


def test_a_vm_that_is_gone_is_refused(vmenv):
    fake, adapter, vm, inj, _ = vmenv
    del fake.vms[vm.handle.name]
    with pytest.raises(SandboxError):
        ensure_ready(adapter, vm, inj, REG)


def test_two_idle_restarts_in_a_row_are_each_accepted(vmenv):
    fake, adapter, vm, inj, _ = vmenv
    for _ in range(2):
        idle_restart(fake, vm.handle.name)
        vm = ensure_ready(adapter, vm, inj, REG)
    assert len(inj.probes) == 2 and vm.handle.boot_id == fake.vms[vm.handle.name].boot_id


# -- the loop --------------------------------------------------------------------------------------------

class Restarting(Env):
    """An Env whose writer VM idles and restarts during every gate, over a real adapter and a fake `sbx`."""

    def __init__(self, tmp_path, repo_factory):
        super().__init__(tmp_path, repo_factory)
        self.fake, self.adapter, self.events_log = make()
        self.handle = self.adapter.create("harness-20261226T063000Z-ab12cd34-writer")
        self.fake.vms[self.handle.name].allows.append("localhost:5555")
        self.inj = FakeInjector()
        self.policy = Policy(Source.DECLARED, "p" * 64, checks=(), network_registries=REG)
        self.seen: list[str] = []

    def session(self, adapter, vm, inj, **kw):
        self.seen.append(vm.handle.boot_id)
        res = self.adapter.exec(vm.handle, ["true"], timeout=5)       # the session needs a valid handle
        if res.run_state is not RunState.EXITED:
            return type(ok())(k=kw["k"], cls=__import__("harness.writer.session", fromlist=["x"]).SessionClass.DIED,
                              detail=res.reason)
        return super().session(adapter, vm, inj, **kw)

    def gate(self, *a, **kw):
        idle_restart(self.fake, self.handle.name)          # the VM idles while the gate runs elsewhere
        return super().gate(*a, **kw)

    def go2(self, **kw):
        from harness.loop import run_loop
        from harness.writer.limits import Limits
        vm = WriterVM(self.handle, "c" * 40)
        return run_loop(self.adapter, self.repo, self.run, self.policy, {}, self.inj, vm, "BRIEFING",
                        limits=Limits(), session=self.session, extract=self.extract, gate=self.gate,
                        clock=lambda: self.clock_now, **kw)


@pytest.fixture
def renv(tmp_path, repo_factory):
    return Restarting(tmp_path, repo_factory)


def test_without_the_fix_a_second_session_dies(renv):
    renv.patches, renv.gates = [renv.good()], [red("check:docs")]
    out = renv.go2()                                              # no ensure_vm: the old behaviour
    assert out.outcome == "escalate" and out.reason == "infra" and "restarted before the run" in out.detail


def test_red_then_idle_restart_then_green_on_the_new_handle(renv):
    renv.patches, renv.gates = [renv.good(), renv.good("print('v3')\n")], [red("check:docs"), green()]
    out = renv.go2(ensure_vm=ensure_ready)
    assert (out.outcome, out.last_verified, out.iterations) == ("gated", 2, 2)
    assert renv.seen[0] != renv.seen[1] and renv.seen[1] == renv.fake.vms[renv.handle.name].boot_id
    assert renv.session_calls[1]["resume_id"] == "sid-1"
    assert [e["name"] for e in renv.events("writer.reattached")] == [renv.handle.name]


def test_two_restarts_across_three_sessions(renv):
    renv.patches = [renv.good(), renv.good("print('v3')\n"), renv.good("print('v4')\n")]
    renv.gates = [red("check:docs"), red("check:lint"), green()]
    out = renv.go2(ensure_vm=ensure_ready)
    assert out.outcome == "gated" and out.iterations == 3 and len(set(renv.seen)) == 3
    assert len(renv.events("writer.reattached")) == 2


def test_a_lost_injector_rule_ends_infra_with_the_reason(renv):
    renv.inj = FakeInjector(fail_probe=True)
    renv.patches, renv.gates = [renv.good()], [red("check:docs")]
    out = renv.go2(ensure_vm=ensure_ready)
    assert out.outcome == "escalate" and out.reason == "infra"
    assert "could not be made ready for session 2" in out.detail and "model injector" in out.detail
    assert len(renv.session_calls) == 1


def test_an_open_install_window_ends_infra_naming_the_host(renv):
    renv.fake.vms[renv.handle.name].allows.append("pypi.org")
    renv.patches, renv.gates = [renv.good()], [red("check:docs")]
    out = renv.go2(ensure_vm=ensure_ready)
    assert out.reason == "infra" and "pypi.org is reachable" in out.detail and len(renv.session_calls) == 1


def test_a_vm_removed_while_the_gate_ran_ends_infra(renv):
    renv.patches, renv.gates = [renv.good()], [red("check:docs")]
    orig = renv.gate

    def gate(*a, **kw):
        out = orig(*a, **kw)
        del renv.fake.vms[renv.handle.name]
        return out
    renv.gate = gate
    out = renv.go2(ensure_vm=ensure_ready)
    assert out.reason == "infra" and "could not be made ready" in out.detail


def test_a_restart_during_a_session_is_still_a_died_session(renv):
    renv.patches = [renv.good()]
    renv.gates = []
    renv.sessions = [lambda kw: __import__("harness.writer.session", fromlist=["x"]).SessionResult(
        k=1, cls=__import__("harness.writer.session", fromlist=["x"]).SessionClass.DIED, detail="sandbox restarted during the run")]
    out = renv.go2(ensure_vm=ensure_ready)
    assert out.reason == "infra" and "restarted during the run" in out.detail
    assert renv.events("writer.reattached") == []


def test_no_restart_means_no_extra_checks_in_the_loop(renv):
    renv.gate = lambda *a, **kw: Env.gate(renv, *a, **kw)         # the VM does not idle
    renv.patches, renv.gates = [renv.good(), renv.good("print('v3')\n")], [red("check:docs"), green()]
    out = renv.go2(ensure_vm=ensure_ready)
    assert out.outcome == "gated" and renv.inj.probes == [] and renv.events("writer.reattached") == []
