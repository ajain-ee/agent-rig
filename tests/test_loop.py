"""Spec: writer-loop. Scripted sessions and gates, a real repo and real patches for the host pre-check."""

import json
import os
from types import SimpleNamespace

import pytest

from conftest import git, make_patch, write_files
from harness import runstore
from harness.gate.gate import GateInfra
from harness.gate.intake import PatchRejected
from harness.loop import run_loop
from harness.policy import Policy, Source
from harness.sandbox import SandboxError
from harness.verdict.types import FeedbackItem, GateResult, GateStatus
from harness.writer.limits import Limits
from harness.writer.session import Counters, SessionClass, SessionResult
from harness.writer.vm import WriterVM

FILES = {"src/app.py": "print('hi')\n", "conftest.py": "# base\n"}


class Env:
    def __init__(self, tmp_path, repo_factory):
        self.repo = repo_factory(FILES)
        self.sha = git(self.repo, "rev-parse", "HEAD")
        self.run = runstore.start_run(tmp_path / "home", "task", self.sha, self.repo)
        self.tmp = tmp_path
        self.n = 0
        self.policy = Policy(Source.DECLARED, "p" * 64, checks=())
        self.sessions: list = []
        self.patches: list = []
        self.gates: list = []
        self.session_calls: list[dict] = []
        self.gate_calls: list[int] = []
        self.clock_now = 0.0

    # -- builders -------------------------------------------------------------------------------
    def patch(self, edit) -> bytes:
        self.n += 1
        return make_patch(self.tmp, self.repo, self.sha, edit, name=f"w{self.n}")

    def good(self, body="print('v2')\n") -> bytes:
        return self.patch(lambda w: write_files(w, {"src/app.py": body}))

    # -- seams ----------------------------------------------------------------------------------
    def session(self, adapter, vm, inj, **kw):
        self.session_calls.append(kw)
        item = self.sessions.pop(0) if self.sessions else ok()
        return item(kw) if callable(item) else SessionResult(**{**item.__dict__, "k": kw["k"]})

    def extract(self, adapter, vm):
        item = self.patches.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def gate(self, adapter, repo, run, policy, baseline, patch, n, **kw):
        self.gate_calls.append(n)
        item = self.gates.pop(0)
        if isinstance(item, Exception):
            raise item
        self.clock_now += getattr(item, "seconds", 0)
        return item

    def go(self, *, limits=None, clock=None):
        vm = WriterVM(SimpleNamespace(name="vm", boot_id="b"), "c" * 40)
        return run_loop(None, self.repo, self.run, self.policy, {}, SimpleNamespace(), vm, "BRIEFING",
                        limits=limits or Limits(), session=self.session, extract=self.extract, gate=self.gate,
                        clock=clock or (lambda: self.clock_now))

    def events(self, name):
        lines = [json.loads(l) for l in (self.run.path / "run.jsonl").read_text().splitlines()]
        return [e for e in lines if e["event"] == name]


@pytest.fixture
def env(tmp_path, repo_factory):
    return Env(tmp_path, repo_factory)


def ok(sid="sid-1", turns=3, cost=0.03):
    return SessionResult(k=0, cls=SessionClass.OK, session_id=sid, subtype="success", turns=turns, cost_usd=cost)


def stop(cls, **kw):
    return SessionResult(k=0, cls=cls, session_id="sid-1", turns=kw.pop("turns", 2), **kw)


def green(restored=()):
    return SimpleNamespace(result=GateResult(GateStatus.GREEN), intake=SimpleNamespace(restored=tuple(restored)))


def red(*failing, restored=(), feedback=None):
    fb = feedback if feedback is not None else tuple(FeedbackItem(f, False, f"{f} failed") for f in failing)
    return SimpleNamespace(result=GateResult(GateStatus.RED, failing_set=tuple(failing), feedback=fb),
                           intake=SimpleNamespace(restored=tuple(restored)))


# -- one iteration ---------------------------------------------------------------------------------

def test_green_first_time_ends_gated_with_that_iteration(env):
    env.patches, env.gates = [env.good()], [green()]
    out = env.go()
    assert (out.outcome, out.reason, out.last_verified, out.iterations) == ("gated", None, 1, 1)
    assert env.session_calls[0]["prompt"] == "BRIEFING" and env.session_calls[0]["resume_id"] is None
    assert [e["decision"] for e in env.events("loop.decision")] == ["green"]
    assert env.events("loop.ended")[0]["last_verified"] == 1 and env.events("writer.started")
    assert env.events("writer.patch")[0]["bytes"] > 0
    assert (env.run.path / "session-1.json").exists()


def test_red_then_green_resumes_once_with_the_feedback_and_the_session_id(env):
    env.patches, env.gates = [env.good(), env.good("print('v3')\n")], [red("tests.a::t", restored=["conftest.py"]), green()]
    env.sessions = [ok("sid-A"), ok("sid-A")]
    out = env.go()
    assert (out.outcome, out.last_verified, out.iterations) == ("gated", 2, 2)
    second = env.session_calls[1]
    assert second["resume_id"] == "sid-A" and second["k"] == 2
    assert "tests.a::t failed" in second["prompt"] and "`conftest.py`" in second["prompt"]
    assert "BRIEFING" not in second["prompt"]


def test_the_same_failing_set_twice_is_a_loop_even_in_a_different_order(env):
    env.patches = [env.good(), env.good("print('v3')\n")]
    env.gates = [red("a", "b"), red("b", "a")]
    out = env.go()
    assert (out.outcome, out.reason, out.iterations) == ("escalate", "loop", 2)
    assert len(env.session_calls) == 2                       # the writer is not resumed a third time


def test_a_different_set_resumes_and_the_retry_limit_bounds_the_run(env):
    env.patches = [env.good(f"print({i})\n") for i in range(2)]
    env.gates = [red("a"), red("b")]
    out = env.go(limits=Limits(retries=1))
    assert (out.reason, out.iterations) == ("limit", 2) and "retry limit of 1" in out.detail


def test_alternating_sets_are_not_a_loop_but_stop_at_the_retry_limit(env):
    env.patches = [env.good(f"print({i})\n") for i in range(4)]
    env.gates = [red("a"), red("b"), red("a"), red("b")]
    out = env.go(limits=Limits(retries=3))
    assert (out.reason, out.iterations) == ("limit", 4)


def test_an_install_failure_repeated_is_a_loop(env):
    env.patches = [env.good(), env.good("print(2)\n")]
    env.gates = [red("install:failed"), red("install:failed")]
    assert env.go().reason == "loop"


# -- empty patches -----------------------------------------------------------------------------------

def test_no_change_once_then_a_fix_never_runs_a_gate_for_the_empty_patch(env):
    env.patches, env.gates = [b"", env.good()], [green()]
    env.sessions = [ok("s"), ok("s")]
    out = env.go()
    assert (out.outcome, out.last_verified) == ("gated", 2)
    assert env.gate_calls == [2]                              # no verifier VM for iteration 1
    assert "no change" in env.session_calls[1]["prompt"]


def test_no_change_twice_escalates_with_its_own_reason(env):
    env.patches, env.gates = [b"", b""], []
    out = env.go()
    assert (out.outcome, out.reason, out.iterations) == ("escalate", "no-change", 2)
    assert env.gate_calls == []


def test_a_patch_with_only_protected_paths_counts_as_no_change(env):
    prot = env.patch(lambda w: (w / "conftest.py").write_text("x = 1\n"))
    env.patches, env.gates = [prot, env.good()], [green()]
    out = env.go()
    assert out.last_verified == 2 and env.gate_calls == [2]
    assert "restored: conftest.py" in out.history[0]


def test_a_refusal_style_session_is_no_change_and_the_message_is_kept(env):
    refusal = SessionResult(k=0, cls=SessionClass.OK, session_id="s", subtype="success", turns=1,
                            message="I can't help with that.")
    env.sessions = [refusal, refusal]
    env.patches = [b"", b""]
    assert env.go().reason == "no-change"


# -- rejection kinds ----------------------------------------------------------------------------------

def test_an_executable_bit_is_taught_not_escalated(env):
    def exe(w):
        write_files(w, {"run.sh": "#!/bin/sh\n"})
        os.chmod(w / "run.sh", 0o755)
    env.patches, env.gates = [env.patch(exe), env.good()], [green()]
    out = env.go()
    assert (out.outcome, out.last_verified) == ("gated", 2)
    assert "executable bit" in env.session_calls[1]["prompt"] and env.gate_calls == [2]


def test_the_same_rejection_twice_is_a_loop(env):
    def exe(w):
        write_files(w, {"run.sh": "#!/bin/sh\n"})
        os.chmod(w / "run.sh", 0o755)
    env.patches = [env.patch(exe), env.patch(exe)]
    out = env.go()
    assert out.reason == "loop" and env.gate_calls == []


def test_an_oversized_patch_is_a_limit(env):
    env.patches = [PatchRejected("patch is larger than 50 MiB", "size")]
    assert env.go().reason == "limit"


@pytest.mark.parametrize("kind", ["apply", "other"])
def test_a_patch_that_does_not_apply_is_infra(env, kind):
    env.patches = [PatchRejected("does not apply", kind)]
    assert env.go().reason == "infra"


def test_a_rejection_from_the_gate_itself_is_handled_by_kind(env):
    env.patches, env.gates = [env.good(), env.good("print(3)\n")], [PatchRejected("symlink in patch: x", "agent"), green()]
    out = env.go()
    assert out.last_verified == 2 and "symlink in patch: x" in env.session_calls[1]["prompt"]


# -- session classes ------------------------------------------------------------------------------------

def test_turn_exhaustion_is_a_limit_and_no_gate_runs(env):
    env.sessions = [stop(SessionClass.TURNS, subtype="error_max_turns")]
    out = env.go()
    assert out.reason == "limit" and "turns" in out.detail and env.gate_calls == []


def test_a_timeout_with_model_traffic_is_a_limit(env):
    env.sessions = [stop(SessionClass.TIMEOUT, detail="no result within 40s", before=Counters(0), after=Counters(4))]
    assert env.go().reason == "limit"


def test_a_timeout_with_no_model_traffic_is_infra(env):
    env.sessions = [stop(SessionClass.TIMEOUT, detail="no result within 40s")]
    out = env.go()
    assert out.reason == "infra" and "injector saw no request" in out.detail


@pytest.mark.parametrize("cls", [SessionClass.DIED, SessionClass.ERROR])
def test_a_dead_vm_or_a_session_error_is_infra(env, cls):
    env.sessions = [stop(cls, detail="boom")]
    out = env.go()
    assert out.reason == "infra" and "boom" in out.detail and env.gate_calls == []


def test_the_adapter_failing_during_a_session_is_infra(env):
    def boom(kw):
        raise SandboxError("daemon gone")
    env.sessions = [boom]
    assert env.go().reason == "infra"


def test_extraction_and_gate_faults_are_infra(env):
    env.patches = [SandboxError("copy failed")]
    assert env.go().reason == "infra"
    env2 = env.__class__(env.tmp / "two", lambda files=None: env.repo)
    env2.patches, env2.gates = [env2.good()], [GateInfra("verifier VM died")]
    assert env2.go().reason == "infra"


def test_a_gate_that_escalates_infra_is_infra(env):
    env.patches = [env.good()]
    env.gates = [SimpleNamespace(result=GateResult(GateStatus.ESCALATE_INFRA, reason="report missing"),
                                 intake=SimpleNamespace(restored=()))]
    out = env.go()
    assert out.reason == "infra" and "report missing" in out.detail


def test_a_gate_that_escalates_unstable_is_an_unstable_check_escalation(env):
    env.patches = [env.good()]
    env.gates = [SimpleNamespace(result=GateResult(GateStatus.ESCALATE_UNSTABLE, reason="unit: 6 of 10 unstable"),
                                 intake=SimpleNamespace(restored=()))]
    out = env.go()
    assert out.outcome == "escalate" and out.reason == "unstable-check" and "6 of 10" in out.detail


# -- limits -----------------------------------------------------------------------------------------------

def test_turns_are_a_running_total_and_each_session_gets_the_remainder(env):
    env.sessions = [ok("s", turns=12), ok("s", turns=5)]
    env.patches = [env.good(), env.good("print(3)\n")]
    env.gates = [red("a"), green()]
    env.go(limits=Limits(turns=60))
    assert [c["turns_left"] for c in env.session_calls] == [60, 48]


def test_a_spent_turn_budget_stops_before_another_session(env):
    env.sessions = [ok("s", turns=60)]
    env.patches, env.gates = [env.good()], [red("a")]
    out = env.go(limits=Limits(turns=60))
    assert out.reason == "limit" and "turn limit" in out.detail and len(env.session_calls) == 1


def test_gate_time_counts_against_the_wall_clock(env):
    slow = red("a")
    slow.seconds = 2000
    env.patches, env.gates = [env.good()], [slow]
    out = env.go(limits=Limits(wall_clock_s=1800))
    assert out.reason == "limit" and "wall-clock" in out.detail and len(env.session_calls) == 1


def test_the_session_gets_the_smaller_of_its_cap_and_the_time_left(env):
    env.patches, env.gates = [env.good()], [green()]
    env.go(limits=Limits(wall_clock_s=100, session_timeout_s=1800))
    assert env.session_calls[0]["time_left"] == 100


def test_a_diff_over_the_limit_stops_before_any_verifier_vm(env):
    env.patches = [env.patch(lambda w: write_files(w, {"src/app.py": "x\n" * 50}))]
    out = env.go(limits=Limits(diff_lines=10))
    assert out.reason == "limit" and "diff-size" not in out.detail and "over the limit" in out.detail
    assert env.gate_calls == []


# -- records ------------------------------------------------------------------------------------------------

def test_decisions_are_logged_in_order(env):
    env.patches = [env.good(), env.good("print(3)\n"), env.good("print(4)\n")]
    env.gates = [red("a"), red("b"), green()]
    env.go()
    assert [(e["n"], e["decision"]) for e in env.events("loop.decision")] == [(1, "resume"), (2, "resume"), (3, "green")]
    assert env.events("loop.decision")[0]["failing"] == ["a"]


def test_every_session_is_recorded_with_its_own_cost(env):
    env.sessions = [ok("s", cost=0.03), ok("s", cost=0.04)]
    env.patches, env.gates = [env.good(), env.good("print(3)\n")], [red("a"), green()]
    env.go()
    costs = [json.loads((env.run.path / f"session-{k}.json").read_text())["cost_usd"] for k in (1, 2)]
    assert costs == [0.03, 0.04]


def test_every_gate_is_recorded_and_the_green_one_is_handed_to_the_caller(env):
    from harness.verdict.types import Finding, FindingKind, Severity
    flaky = Finding(FindingKind.FLAKY, Severity.NON_BLOCKING, False, ("tests.a::t",), "flaked once", "unit")
    g2 = SimpleNamespace(result=GateResult(GateStatus.GREEN, findings=(flaky,)),
                         intake=SimpleNamespace(restored=("conftest.py",), findings=()),
                         lockfile_changed="uv.lock", reran=("unit",), notes=("n",))
    env.patches, env.gates = [env.good(), env.good("print(3)\n")], [red("a"), g2]
    out = env.go()
    first = json.loads((env.run.path / "gate-1.json").read_text())
    second = json.loads((env.run.path / "gate-2.json").read_text())
    assert first["result"]["status"] == "red" and first["result"]["failing_set"] == ["a"]
    assert second["result"]["status"] == "green" and second["result"]["findings"][0]["kind"] == "flaky"
    assert second["lockfile_changed"] == "uv.lock" and second["reran"] == ["unit"] and second["restored"] == ["conftest.py"]
    assert out.gate_record == second


# -- budget (change s7-budget-branch-report) -------------------------------------------------------

def test_every_session_gets_the_remaining_budget_as_its_cap(env):
    env.patches = [env.good(), env.good("print(3)\n")]
    env.gates = [red("a"), green()]
    env.sessions = [ok("sid-A", cost=1.2), ok("sid-A", cost=2.0)]
    out = env.go(limits=Limits(budget_usd=5.0))
    assert out.outcome == "gated"
    assert [c["budget_cap"] for c in env.session_calls] == [5.0, 3.8]


def test_the_records_hold_the_cap_and_the_per_session_cost_not_a_sum(env):
    env.patches = [env.good(), env.good("print(3)\n")]
    env.gates = [red("a"), green()]
    env.sessions = [ok("sid-A", cost=1.2), ok("sid-A", cost=2.0)]
    env.go(limits=Limits(budget_usd=5.0))
    docs = [json.loads((env.run.path / f"session-{k}.json").read_text()) for k in (1, 2)]
    assert [d["budget_cap_usd"] for d in docs] == [5.0, 3.8]
    assert [d["cost_usd_total"] for d in docs] == [1.2, 2.0]
    assert docs[1]["cost_usd_session"] == pytest.approx(0.8)


def test_too_little_left_ends_budget_before_any_session_starts(env):
    env.patches = [env.good()]
    env.gates = [red("a")]
    env.sessions = [ok("sid-A", cost=1.7)]
    out = env.go(limits=Limits(budget_usd=2.0))
    assert (out.outcome, out.reason, out.iterations) == ("escalate", "budget", 1)
    assert len(env.session_calls) == 1 and "estimated" in out.detail and "$2.00" in out.detail
    assert env.events("loop.decision")[-1]["reason"] == "budget"


def test_the_floor_is_checked_against_the_latest_total_not_a_sum(env):
    env.patches = [env.good(), env.good("print(3)\n"), env.good("print(4)\n")]
    env.gates = [red("a"), red("b"), green()]
    env.sessions = [ok("sid-A", cost=1.0), ok("sid-A", cost=1.8), ok("sid-A", cost=2.2)]
    out = env.go(limits=Limits(budget_usd=2.8))          # summed it would be 3.8 and stop after two sessions
    assert out.outcome == "gated" and len(env.session_calls) == 3


def test_a_session_that_stops_on_its_cap_ends_budget_without_a_retry(env):
    env.sessions = [stop(SessionClass.BUDGET, subtype="error_max_budget_usd", cost_usd=3.9)]
    out = env.go(limits=Limits(budget_usd=4.0))
    assert (out.outcome, out.reason) == ("escalate", "budget")
    assert "budget cap" in out.detail and "one turn" in out.detail and len(env.session_calls) == 1
    assert env.gate_calls == []


def test_an_unknown_cost_passes_no_cap_and_never_trips_the_floor(env):
    env.patches = [env.good(), env.good("print(3)\n")]
    env.gates = [red("a"), green()]
    env.sessions = [ok("sid-A", cost=None), ok("sid-A", cost=None)]
    out = env.go(limits=Limits(budget_usd=1.0))
    assert out.outcome == "gated"
    assert [c["budget_cap"] for c in env.session_calls] == [1.0, None]
