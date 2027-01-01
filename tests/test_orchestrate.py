"""Spec: writer-loop, run order and cleanup (fake `sbx`, scripted loop)."""

import json
import subprocess

import pytest

from conftest import make_repo
from fakesbx import Behave, FakeSbx
from harness import orchestrate, runstore
from harness.loop import LoopOutcome
from harness.policy import Policy, PolicyCheck, Source
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import CheckSpec


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo", {"a.txt": "x\n"})
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]).decode().strip()
    run = runstore.start_run(tmp_path / "home", "task", sha, repo)
    fake = FakeSbx()
    pol = Policy(Source.DECLARED, "p" * 64, checks=(PolicyCheck(CheckSpec(id="unit"), "true"),))
    return repo, run, fake, SbxAdapter(fake, clock=fake.clock, on_event=run.log), pol, tmp_path / "home"


def events(run):
    return [json.loads(l)["event"] for l in (run.path / "run.jsonl").read_text().splitlines()]


def stub_world(monkeypatch, run_loop, inj_probe_fails=False):
    from fakeinj import FakeInjector
    from contextlib import contextmanager

    @contextmanager
    def inj_cm(runlog=None):
        runlog.log("injector.started", port=1)
        try:
            yield FakeInjector(fail_probe=inj_probe_fails)
        finally:
            runlog.log("injector.stopped", port=1, requests=0, denied=0, upstream_errors=0)
    monkeypatch.setattr(orchestrate, "model_injector", inj_cm)
    monkeypatch.setattr(orchestrate, "run_baseline",
                        lambda *a, **k: type("B", (), {"outcomes": {}})())
    monkeypatch.setattr(orchestrate, "run_loop", run_loop)


def test_the_writer_vm_is_destroyed_before_the_injector_stops(env, monkeypatch):
    repo, run, fake, adapter, pol, home = env
    stub_world(monkeypatch, lambda *a, **k: LoopOutcome("gated", None, "ok", 1, 1))
    out = orchestrate.execute(run, pol, "task", (), repo, home, adapter=adapter)
    assert out.outcome == "gated" and fake.vms == {}
    ev = events(run)
    assert ev.index("sandbox.destroyed") < ev.index("injector.stopped")


def test_an_exception_in_the_loop_still_cleans_up_in_order(env, monkeypatch):
    repo, run, fake, adapter, pol, home = env

    def boom(*a, **k):
        raise KeyboardInterrupt
    stub_world(monkeypatch, boom)
    with pytest.raises(KeyboardInterrupt):
        orchestrate.execute(run, pol, "task", (), repo, home, adapter=adapter)
    ev = events(run)
    assert fake.vms == {} and ev.index("sandbox.destroyed") < ev.index("injector.stopped")


def test_a_baseline_failure_creates_no_writer_vm_and_is_infra(env, monkeypatch):
    repo, run, fake, adapter, pol, home = env
    from harness.gate.baseline import BaselineInfra
    stub_world(monkeypatch, lambda *a, **k: pytest.fail("loop must not run"))

    def bad(*a, **k):
        raise BaselineInfra("report missing")
    monkeypatch.setattr(orchestrate, "run_baseline", bad)
    out = orchestrate.execute(run, pol, "task", (), repo, home, adapter=adapter)
    assert (out.outcome, out.reason) == ("escalate", "infra") and "report missing" in out.detail
    assert not any(c[1] == "create" for c in fake.calls)


def test_an_unreachable_injector_is_infra_and_nothing_is_left(env, monkeypatch):
    repo, run, fake, adapter, pol, home = env
    stub_world(monkeypatch, lambda *a, **k: pytest.fail("loop must not run"), inj_probe_fails=True)
    out = orchestrate.execute(run, pol, "task", (), repo, home, adapter=adapter)
    assert out.reason == "infra" and "injector" in out.detail and fake.vms == {}


def test_a_missing_credential_is_infra(env, monkeypatch):
    repo, run, fake, adapter, pol, home = env
    from harness.injector.credential import CredentialNotFound
    stub_world(monkeypatch, lambda *a, **k: pytest.fail("no"))
    monkeypatch.setattr(orchestrate, "model_injector", lambda runlog=None: (_ for _ in ()).throw(CredentialNotFound("none")))
    out = orchestrate.execute(run, pol, "task", (), repo, home, adapter=adapter)
    assert out.reason == "infra" and "none" in out.detail


# -- network record and budget (change s7-budget-branch-report) ------------------------------------

def test_the_writer_vms_policy_log_is_stored_before_the_vm_is_destroyed(env, monkeypatch):
    from harness.sandbox.base import PolicyEntry
    repo, run, fake, adapter, pol, home = env
    seen = {}

    def loop(*a, **k):
        seen["limits"] = k["limits"]
        return LoopOutcome("gated", None, "ok", 1, 1)
    stub_world(monkeypatch, loop)
    adapter.policy_log = lambda handle: [PolicyEntry("pypi.org", True, "install", "", 4),
                                         PolicyEntry("evil.example", False, "default", "not allowed", 1)]
    orchestrate.execute(run, pol, "task", (), repo, home, adapter=adapter, budget_usd=3.5)
    doc = json.loads((run.path / "network.json").read_text())
    assert doc["vm"] == "writer" and [(e["host"], e["allowed"], e["count"]) for e in doc["entries"]] == [
        ("pypi.org", True, 4), ("evil.example", False, 1)]
    assert seen["limits"].budget_usd == 3.5 and fake.vms == {}


def test_an_unreadable_policy_log_never_fails_the_run(env, monkeypatch):
    from harness.sandbox.base import SandboxError
    repo, run, fake, adapter, pol, home = env
    stub_world(monkeypatch, lambda *a, **k: LoopOutcome("gated", None, "ok", 1, 1))

    def broken(handle):
        raise SandboxError("sbx policy log failed")
    adapter.policy_log = broken
    out = orchestrate.execute(run, pol, "task", (), repo, home, adapter=adapter)
    assert out.outcome == "gated"
    doc = json.loads((run.path / "network.json").read_text())
    assert "entries" not in doc and "sbx policy log failed" in doc["error"]


def test_an_unstable_baseline_ends_escalate_unstable_check(env, monkeypatch):
    from harness.gate.baseline import BaselineUnstable
    repo, run, fake, adapter, pol, home = env

    def unstable(*a, **k):
        raise BaselineUnstable("unit: 6 of 10 baseline tests are unstable")
    stub_world(monkeypatch, lambda *a, **k: pytest.fail("no loop"))
    monkeypatch.setattr(orchestrate, "run_baseline", unstable)
    out = orchestrate.execute(run, pol, "task", (), repo, home, adapter=adapter)
    assert out.outcome == "escalate" and out.reason == "unstable-check" and "unit" in out.detail
