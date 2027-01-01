"""Spec: gate-run."""

import json
import re

import pytest

from conftest import git, make_patch, write_files
from fakesbx import Behave, FakeSbx
from hostcat import approve, open_gate
from harness import runstore
from harness.gate.baseline import BaselineCache, run_baseline
from harness.gate.checks import RunnableCheck
from harness.gate.gate import GateInfra, run_gate, runnable_checks
from harness.gate.intake import PatchRejected
from harness.gate.prepare import INSTALL_KEY
from harness.policy import Policy, PolicyCheck, Source
from harness.sandbox import CapabilityError
from harness.sandbox.base import Capability
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import CheckOutcome, CheckSpec, GateStatus, RunState, TestResult, TestStatus

OK = b'<testsuite><testcase classname="a" name="t1"/><testcase classname="a" name="t2"/></testsuite>'
BREAKS = b'<testsuite><testcase classname="a" name="t1"/><testcase classname="a" name="t2"><failure message="x"/></testcase></testsuite>'
PATH = "/tmp/harness-out/unit.xml"

BASELINE = {"unit": CheckOutcome("unit", 0, RunState.EXITED, 60.0, tests=(
    TestResult("a::t1", TestStatus.PASSED), TestResult("a::t2", TestStatus.PASSED)))}


def writes(data, rc=0, seconds=5.0):
    return Behave(rc=rc, seconds=seconds, effect=lambda vm: vm.files.__setitem__(PATH, ("file", data)))


@pytest.fixture
def env(repo_factory, tmp_path):
    repo = repo_factory({"src/a.py": "x\n", "conftest.py": "# base\n", "uv.lock": "version = 1\n"})
    sha = git(repo, "rev-parse", "HEAD")
    fake = FakeSbx()

    class E:
        pass
    e = E()
    e.repo, e.sha, e.tmp, e.fake = repo, sha, tmp_path, fake
    e.adapter = SbxAdapter(fake, clock=fake.clock)
    approve(tmp_path / "home")
    e.run = runstore.start_run(tmp_path / "home", "task", sha, repo)
    spec = CheckSpec(id="unit", junit="unit.xml")
    e.policy = Policy(Source.DECLARED, "p" * 64, checks=(PolicyCheck(spec, "pytest"),))
    e.patch = make_patch(tmp_path, repo, sha, lambda w: (w / "src/a.py").write_text("y\n"))
    return e


def gate(e, *, policy=None, patch=None, baseline=BASELINE, n=1, scanner=None, **kw):
    return run_gate(e.adapter, e.repo, e.run, policy or e.policy, baseline, e.patch if patch is None else patch, n,
                    scanner=scanner, **kw)


def creates(fake):
    return [c[3] for c in fake.calls if c[1] == "create"]


def test_green_gate_uses_one_fresh_vm_and_destroys_it(env):
    env.fake.then(Behave(), writes(OK))                      # check-empty, the check
    g = gate(env)
    assert g.result.status is GateStatus.GREEN and g.reran == ()
    assert len(creates(env.fake)) == 1 and not env.fake.vms
    assert creates(env.fake)[0].endswith("-verifier-1")


def test_new_failure_is_red_with_the_test_in_the_failing_set(env):
    env.fake.then(Behave(), writes(BREAKS, rc=1), Behave(), writes(BREAKS, rc=1))
    g = gate(env)
    assert g.result.status is GateStatus.RED and "a::t2" in g.result.failing_set
    assert g.reran == ("unit",) and len(creates(env.fake)) == 2


def test_flaky_failure_is_rerun_in_a_second_fresh_vm_and_not_red(env):
    env.fake.then(Behave(), writes(BREAKS, rc=1), Behave(), writes(OK))
    g = gate(env)
    names = creates(env.fake)
    assert g.result.status is GateStatus.GREEN and g.reran == ("unit",)
    assert any(f.kind.value == "flaky" for f in g.result.findings)
    assert names[0].endswith("-verifier-1") and names[1].endswith("-verifier-rerun-1") and not env.fake.vms


def test_only_the_named_report_is_read_as_evidence(env):
    def effect(vm):
        vm.files[PATH] = ("file", OK)
        vm.files["/tmp/harness-out/other.xml"] = ("file", BREAKS)
    env.fake.then(Behave(), Behave(effect=effect))
    gate(env)
    copied = [c[2] for c in env.fake.calls if c[1] == "cp" and ":" in c[2] and not c[2].startswith("/")]
    assert copied == [f"{creates(env.fake)[0]}:{PATH}"]


def test_absent_report_is_judged_infra_by_s2(env):
    env.fake.then(Behave(), Behave(rc=0))
    assert gate(env).result.status is GateStatus.ESCALATE_INFRA


def test_timeout_is_red_and_uses_a_timeout_from_the_baseline(env):
    env.fake.then(Behave(), Behave(hang=True), Behave(), Behave(hang=True))   # re-run times out as well
    g = gate(env)
    assert g.result.status is GateStatus.RED
    wrapped = [c for c in env.fake.commands("exec") if "timeout" in c and "pytest" in " ".join(c)][0]
    assert wrapped[wrapped.index("timeout") + 3] == "180"        # 3 x the 60 s baseline duration


def test_sandbox_death_is_infra(env):
    env.fake.then(Behave(), Behave(effect=lambda vm: vm.restart()))
    assert gate(env).result.status is GateStatus.ESCALATE_INFRA


def test_vm_is_destroyed_when_something_goes_wrong(env):
    env.fake.cp_rc = 1
    with pytest.raises(GateInfra):
        gate(env)
    assert not env.fake.vms


def test_vm_is_destroyed_on_interrupt(env):
    def interrupt(vm):
        raise KeyboardInterrupt
    env.fake.then(Behave(), Behave(effect=interrupt))
    with pytest.raises(KeyboardInterrupt):
        gate(env)
    assert not env.fake.vms


def test_missing_capability_stops_before_any_vm(env):
    class NoNet(SbxAdapter):
        def capabilities(self):
            return frozenset({Capability.OWN_KERNEL})
    adapter = NoNet(env.fake, clock=env.fake.clock)
    with pytest.raises(CapabilityError, match="per-sandbox-network"):
        run_gate(adapter, env.repo, env.run, env.policy, BASELINE, env.patch, 1, scanner=None)
    assert env.fake.calls == []


def test_rejected_patch_creates_no_vm(env):
    with pytest.raises(PatchRejected):
        gate(env, patch=b"garbage\n")
    assert creates(env.fake) == []


def test_baseline_must_cover_every_check(env):
    with pytest.raises(ValueError, match="unit"):
        gate(env, baseline={})


def test_protected_restores_are_reported_and_secrets_reach_judge(env):
    from harness.gate.secrets import Leak
    patch = make_patch(env.tmp, env.repo, env.sha, lambda w: (
        (w / "conftest.py").write_text("evil\n"), write_files(w, {"src/k.py": "KEY=AKIA1\n"})), name="w2")
    scan = lambda files: [Leak("aws-key", p, 1, "fp") for p, d in files.items() if b"AKIA1" in d]
    env.fake.then(Behave(), writes(OK))
    g = gate(env, patch=patch, scanner=scan)
    assert g.intake.restored == ("conftest.py",)
    assert g.result.status is GateStatus.RED and "secret:aws-key at src/k.py:1" in g.result.failing_set


def test_events_and_patch_are_stored(env):
    env.fake.then(Behave(), writes(OK))
    gate(env)
    lines = [json.loads(l) for l in (env.run.path / "run.jsonl").read_text().splitlines()]
    events = [l["event"] for l in lines]
    assert events.index("gate.started") < events.index("gate.check") < events.index("gate.ended")
    assert (env.run.path / "patch-1.diff").read_bytes() == env.patch
    assert json.loads((env.run.path / "intake-1.json").read_text())["changed"] == [{"path": "src/a.py", "status": "M"}]


def test_run_subset_is_reported_as_skipped(env):
    spec = CheckSpec(id="unit", junit="unit.xml")
    policy = Policy(Source.DECLARED, "p" * 64, checks=(PolicyCheck(spec, "pytest", run_subset="pytest {files}"),))
    env.fake.then(Behave(), writes(OK))
    assert "old-tests check skipped" in gate(env, policy=policy).notes[0]


# -- install ---------------------------------------------------------------------------

def with_install(env):
    spec = CheckSpec(id="unit", junit="unit.xml")
    return Policy(Source.DECLARED, "p" * 64, checks=(PolicyCheck(spec, "pytest"),), install="uv sync --frozen",
                  network_registries=("pypi.org",))


def test_install_failure_with_an_unchanged_lockfile_is_infra(env):
    env.fake.then(Behave(), Behave(rc=1, err=b"network is unreachable"))
    with pytest.raises(GateInfra, match="unreachable"):
        gate(env, policy=with_install(env))
    assert not env.fake.vms


def test_install_failure_after_a_lockfile_change_is_red_without_judge(env):
    patch = make_patch(env.tmp, env.repo, env.sha, lambda w: (w / "uv.lock").write_text("version = 1\nbad = 1\n"), name="w3")
    env.fake.then(Behave(), Behave(rc=1, err=b"No solution found: nopkg"))
    g = gate(env, policy=with_install(env), patch=patch)
    assert g.lockfile_changed == "uv.lock"
    assert g.result.status is GateStatus.RED and g.result.failing_set == (INSTALL_KEY,)
    assert "nopkg" in g.result.feedback[0].excerpt
    assert len(creates(env.fake)) == 1 and not env.fake.vms


def test_lockfile_change_that_installs_is_judged_by_the_checks(env):
    patch = make_patch(env.tmp, env.repo, env.sha, lambda w: (w / "uv.lock").write_text("version = 1\nnew = 1\n"), name="w3")
    env.fake.then(Behave(), Behave(), writes(OK))
    g = gate(env, policy=with_install(env), patch=patch)
    assert g.result.status is GateStatus.GREEN and g.lockfile_changed == "uv.lock"


def test_a_baseline_from_run_baseline_feeds_the_gate(env, tmp_path):
    env.fake.then(Behave(), writes(OK), Behave(), writes(OK))        # two probe runs
    cache = BaselineCache(tmp_path / "cache")
    approve(tmp_path / "home2")
    base = run_baseline(env.adapter, env.repo, runstore.start_run(tmp_path / "home2", "t", env.sha, env.repo),
                        env.policy, runnable_checks(env.policy), cache, tool_versions="v")
    env.fake.then(Behave(), writes(OK))
    assert gate(env, baseline=base.outcomes).result.status is GateStatus.GREEN
