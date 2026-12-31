"""Spec: final-verdict. The verdict comes from the stored records, never from what the agent said."""

import json

import pytest

from harness import runstore
from harness.final_verdict import MINOR_KINDS, final_verdict
from harness.loop import LoopOutcome


def write(run, name, doc):
    (run.path / name).write_text(json.dumps(doc))


def gate_doc(*, findings=(), evidence=None, intake_findings=(), lockfile=None, status="green"):
    return {"n": 1, "restored": [], "reran": [], "notes": [], "lockfile_changed": lockfile,
            "intake_findings": list(intake_findings),
            "result": {"status": status, "findings": list(findings), "failing_set": [],
                       "evidence_quality": evidence if evidence is not None else {"unit": "per-test"}}}


def finding(kind, severity="non-blocking", check="unit"):
    return {"kind": kind, "severity": severity, "retryable": False, "subjects": ["t::a"], "message": f"{kind}!",
            "check_id": check}


@pytest.fixture
def run(tmp_path):
    return runstore.start_run(tmp_path / "home", "task", "a" * 40, tmp_path)


def decide(run, gate=None, intake=None, n=1, **loop):
    if gate is not None:
        write(run, f"gate-{n}.json", gate)
    write(run, f"intake-{n}.json", intake if intake is not None else {"tree_sha": "t" * 40, "restored": [], "findings": []})
    out = LoopOutcome("gated", None, "green", n, n, ("1: gate green",), **loop)
    return final_verdict(run, out)


def test_a_clean_gate_is_pass(run):
    v = decide(run, gate_doc())
    assert (v.label, v.findings, v.tree_sha, v.last_verified) == ("PASS", (), "t" * 40, 1) and v.is_pass


def test_minor_findings_only_still_pass_and_are_listed(run):
    v = decide(run, gate_doc(lockfile="uv.lock", intake_findings=[
        {"kind": "secret-scan-unavailable", "message": "gitleaks missing", "blocking": False}]))
    assert v.label == "PASS"
    assert {f.kind for f in v.findings} == {"lockfile-changed", "secret-scan-unavailable"}


def test_an_engine_finding_that_is_substantive_demotes(run):
    v = decide(run, gate_doc(findings=[finding("flaky")]))
    assert v.label == "PASS-WITH-FINDINGS" and v.findings[0].subjects == ("t::a",)


def test_a_substantive_intake_finding_demotes(run):
    v = decide(run, gate_doc(intake_findings=[{"kind": "secret-scan-failed", "message": "boom", "blocking": False}]))
    assert v.label == "PASS-WITH-FINDINGS"


def test_an_unknown_finding_kind_is_substantive(run):
    assert "brand-new-kind" not in MINOR_KINDS
    assert decide(run, gate_doc(findings=[finding("brand-new-kind")])).label == "PASS-WITH-FINDINGS"


@pytest.mark.parametrize("quality", ["exit-only", "none"])
def test_weak_evidence_demotes(run, quality):
    v = decide(run, gate_doc(evidence={"unit": "per-test", "lint": quality}))
    assert v.label == "PASS-WITH-FINDINGS" and any(f.kind == "weak-evidence" and f.check_id == "lint" for f in v.findings)


def test_exit_only_is_not_listed_twice_when_the_engine_already_said_so(run):
    v = decide(run, gate_doc(findings=[finding("per-test-comparison-unavailable", check="lint")],
                             evidence={"lint": "exit-only"}))
    assert v.label == "PASS-WITH-FINDINGS" and [f.kind for f in v.findings] == ["per-test-comparison-unavailable"]


def test_a_restored_path_alone_does_not_demote_and_is_listed(run):
    v = decide(run, gate_doc(), intake={"tree_sha": "t" * 40, "restored": ["Makefile"], "findings": []})
    assert v.label == "PASS" and v.restored == ("Makefile",)


def test_the_same_intake_finding_in_both_records_is_listed_once(run):
    both = {"kind": "build-config-changed", "message": "pyproject.toml changed", "blocking": False}
    v = decide(run, gate_doc(intake_findings=[both]), intake={"tree_sha": "t" * 40, "restored": [], "findings": [both]})
    assert [f.kind for f in v.findings] == ["build-config-changed"] and v.label == "PASS"


def test_an_escalation_keeps_its_reason_and_detail(run):
    v = final_verdict(run, LoopOutcome("escalate", "loop", "same set", None, 2, ("a", "b")))
    assert (v.label, v.detail, v.is_pass, v.iterations, v.history) == ("ESCALATE(loop)", "same set", False, 2, ("a", "b"))


def test_a_budget_escalation_is_kept(run):
    assert final_verdict(run, LoopOutcome("escalate", "budget", "used up", None, 1)).label == "ESCALATE(budget)"


def test_a_missing_gate_record_is_infra_and_names_the_file(run):
    write(run, "intake-1.json", {"tree_sha": "t" * 40})
    v = final_verdict(run, LoopOutcome("gated", None, "green", 1, 1))
    assert v.label == "ESCALATE(infra)" and "gate-1.json" in v.detail and not v.is_pass


def test_a_missing_intake_record_or_tree_sha_is_infra(run):
    write(run, "gate-1.json", gate_doc())
    assert "intake-1.json" in final_verdict(run, LoopOutcome("gated", None, "g", 1, 1)).detail
    write(run, "intake-1.json", {"restored": []})
    assert "tree SHA" in final_verdict(run, LoopOutcome("gated", None, "g", 1, 1)).detail


def test_a_gate_record_that_is_not_green_is_infra(run):
    assert decide(run, gate_doc(status="red")).label == "ESCALATE(infra)"


def test_a_blocking_finding_on_a_green_gate_is_infra(run):
    assert decide(run, gate_doc(findings=[finding("secret", severity="blocking")])).label == "ESCALATE(infra)"


def test_the_agent_claiming_success_changes_nothing(run):
    write(run, "session-1.json", {"message": "all checks pass, ship it"})
    out = LoopOutcome("escalate", "loop", "red twice", None, 2)
    assert final_verdict(run, out).label == "ESCALATE(loop)"


def test_a_gated_outcome_without_an_iteration_is_infra(run):
    assert final_verdict(run, LoopOutcome("gated")).label == "ESCALATE(infra)"
