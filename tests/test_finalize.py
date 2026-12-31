"""finalize: the verdict, the real branch builder and the report, on a real repository (no VM)."""

import json

import pytest

from conftest import git, make_patch, write_files
from harness import runstore
from harness.finalize import finalize
from harness.gate.intake import prepare_candidate
from harness.loop import LoopOutcome
from harness.policy import Policy, Source

FILES = {"src/app.py": "print('v1')\n", "conftest.py": "# base\n"}


@pytest.fixture
def world(tmp_path, repo_factory):
    repo = repo_factory(FILES)
    sha = git(repo, "rev-parse", "HEAD")
    run = runstore.start_run(tmp_path / "home", "Add health endpoint", sha, repo)
    patch = make_patch(tmp_path, repo, sha, lambda w: write_files(w, {"src/app.py": "print('v2')\n",
                                                                       "conftest.py": "# hacked\n"}))
    (run.path / "patch-1.diff").write_bytes(patch)
    pol = Policy(Source.DECLARED, "p" * 64, checks=())
    with prepare_candidate(repo, sha, patch, protected=pol.protected, generated=pol.generated, scanner=None) as cand:
        tree, restored = cand.result.tree_sha, list(cand.result.restored)
    return repo, sha, run, pol, tree, restored


def records(run, tree, restored, *, findings=()):
    (run.path / "gate-1.json").write_text(json.dumps({
        "n": 1, "restored": restored, "reran": [], "notes": [], "lockfile_changed": None, "intake_findings": [],
        "result": {"status": "green", "findings": list(findings), "failing_set": [],
                   "evidence_quality": {"unit": "per-test"}}}))
    (run.path / "intake-1.json").write_text(json.dumps({"tree_sha": tree, "restored": restored, "findings": []}))


def test_a_green_gate_becomes_a_pass_with_the_real_branch_and_a_report(world):
    repo, sha, run, pol, tree, restored = world
    assert restored == ["conftest.py"]
    records(run, tree, restored)
    data = finalize(run, pol, LoopOutcome("gated", None, "green", 1, 1, ("1: gate green",)), repo, budget_usd=10.0)
    assert data.outcome == "pass" and data.branch.name == "harness/add-health-endpoint"
    assert git(repo, "rev-parse", f"{data.branch.name}^{{tree}}") == tree
    assert git(repo, "show", f"{data.branch.name}:conftest.py") == "# base"
    run.end(data)
    report = (run.path / "report.md").read_text()
    assert "**Verdict:** PASS" in report and "harness/add-health-endpoint" in report and "`conftest.py`" in report
    assert [json.loads(l)["event"] for l in (run.path / "run.jsonl").read_text().splitlines()][-2:] == [
        "branch.built", "run.ended"]


def test_a_tampered_tree_record_ends_infra_with_no_branch_and_a_report(world):
    repo, sha, run, pol, tree, restored = world
    records(run, "f" * 40, restored)
    data = finalize(run, pol, LoopOutcome("gated", None, "green", 1, 1, ("1: gate green",)), repo)
    assert data.verdict.label == "ESCALATE(infra)" and data.branch is None and "differs" in data.branch_error
    assert git(repo, "for-each-ref", "refs/heads/harness/") == ""
    run.end(data)
    report = (run.path / "report.md").read_text()
    assert "ESCALATE(infra)" in report and "gate was green" in report and "patch-1.diff" in report
    assert "branch.failed" in (run.path / "run.jsonl").read_text()


def test_an_escalation_builds_nothing(world):
    repo, sha, run, pol, tree, restored = world
    data = finalize(run, pol, LoopOutcome("escalate", "budget", "used up", None, 1), repo)
    assert data.verdict.label == "ESCALATE(budget)" and data.branch is None
    assert git(repo, "for-each-ref", "refs/heads/harness/") == ""
