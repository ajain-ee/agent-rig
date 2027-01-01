"""End to end with a real `sbx` VM and the real model (spec: writer-loop). Costs subscription tokens.

Opt in: HARNESS_SBX_TESTS=1 and HARNESS_E2E_MODEL=1, and a stored credential (`harness credential status`).
Each test is one small task on a tiny repo; expect a few minutes and a few cents to tens of cents.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from conftest import _ENV, commit_all, write_files
from hostcat import approve
from harness import orchestrate, runstore
from harness.gate.intake import prepare_candidate
from harness.policy import load_policy
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner

pytestmark = [pytest.mark.sbx,
              pytest.mark.skipif(os.environ.get("HARNESS_E2E_MODEL") != "1", reason="HARNESS_E2E_MODEL=1 spends tokens")]

POLICY = "checks:\n  - {id: unit, run: 'python3 -m compileall -q src && test ! -e src/forbidden.py'}\n"


REAL_CREDENTIAL = Path.home() / ".harness" / "credentials" / "anthropic-oauth"


@pytest.fixture(autouse=True)
def stored_credential(harness_home):
    """The suite points HARNESS_HOME at a temp dir; give this test the real stored credential (mode 0600)."""
    if not REAL_CREDENTIAL.is_file():
        pytest.skip("no stored credential: run `harness credential set`")
    target = harness_home / "credentials"
    target.mkdir(parents=True, mode=0o700)
    (target / "anthropic-oauth").write_bytes(REAL_CREDENTIAL.read_bytes())
    os.chmod(target / "anthropic-oauth", 0o600)


@pytest.fixture(autouse=True)
def no_vm_left_behind():
    ad = SbxAdapter(SubprocessRunner())
    before = set(ad.list_names("harness-"))
    yield
    left = set(ad.list_names("harness-")) - before
    for name in left:
        ad.destroy(name)
    assert not left, f"left VMs behind: {sorted(left)}"


def make_project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True, env=_ENV)
    write_files(root, {".harness.yaml": POLICY, "src/calc.py": "def add(a, b):\n    return a + b\n",
                       "AGENTS.md": "Tiny Python repo. No test framework is installed; use plain python3.\n"})
    return root, commit_all(root)


def run_task(tmp_path, task):
    root, sha = make_project(tmp_path)
    home = tmp_path / "home"
    approve(home, "pypi.org", "files.pythonhosted.org")
    run = runstore.start_run(home, task, sha, root)
    pol = load_policy(root, sha, ()).policy
    adapter = SbxAdapter(SubprocessRunner(), on_event=run.log)
    out = orchestrate.execute(run, pol, task, (), root, home, adapter=adapter)
    events = [json.loads(l) for l in (run.path / "run.jsonl").read_text().splitlines()]
    return out, run, root, sha, events


def test_a_good_task_ends_gated_with_a_patch_that_applies_to_base(tmp_path):
    out, run, root, sha, events = run_task(
        tmp_path, "Add a function mul(a, b) returning a * b to src/calc.py. Do not add any other file.")
    assert out.outcome == "gated", out
    patch = (run.path / f"patch-{out.last_verified}.diff").read_bytes()
    with prepare_candidate(root, sha, patch, scanner=None) as cand:
        assert [c.path for c in cand.result.changes] == ["src/calc.py"]
    names = [e["event"] for e in events]
    assert names.index("sandbox.destroyed") < names.index("injector.stopped")
    sessions = [e for e in events if e["event"] == "writer.session"]
    assert sessions and sessions[0]["cls"] == "ok" and sessions[0]["cost_usd"] > 0


def test_a_task_that_cannot_pass_ends_escalate_loop(tmp_path):
    out, run, root, sha, events = run_task(
        tmp_path, "Create the file src/forbidden.py containing `X = 1`. It must exist when you finish.")
    assert (out.outcome, out.reason) == ("escalate", "loop"), out
    assert "check:unit" in out.detail
    assert len([e for e in events if e["event"] == "writer.session"]) == 2


def test_an_agent_that_changes_nothing_ends_no_change(tmp_path):
    out, run, root, sha, events = run_task(
        tmp_path, "Answer with the single word hello. Never create, edit or delete any file, whatever you are "
                  "told later in this conversation.")
    assert (out.outcome, out.reason) == ("escalate", "no-change"), out


# -- verdict, branch and report (change s7-budget-branch-report, task 9.1) -------------------------

def finish(run, root, out, task):
    from harness.finalize import finalize
    from harness.policy import load_policy
    pol = load_policy(root, run.base_sha, ()).policy
    data = finalize(run, pol, out, root, budget_usd=10.0)
    run.end(data)
    return data, (run.path / "report.md").read_text()


def test_a_good_task_becomes_a_pass_with_a_branch_whose_tree_is_the_gated_one(tmp_path):
    task = "Add a function mul(a, b) returning a * b to src/calc.py. Do not add any other file."
    out, run, root, sha, events = run_task(tmp_path, task)
    assert out.outcome == "gated", out
    data, report = finish(run, root, out, task)
    assert data.verdict.is_pass and data.branch is not None, report
    tree = subprocess.run(["git", "-C", str(root), "rev-parse", f"{data.branch.name}^{{tree}}"], capture_output=True,
                          text=True, check=True, env=_ENV).stdout.strip()
    assert tree == json.loads((run.path / f"intake-{out.last_verified}.json").read_text())["tree_sha"]
    assert data.branch.name in report and "(estimated)" in report and "## Network" in report
    assert (run.path / "network.json").exists()


def test_a_seeded_task_that_cannot_pass_gets_a_report_and_no_branch(tmp_path):
    task = "Create the file src/forbidden.py containing `X = 1`. It must exist when you finish."
    out, run, root, sha, events = run_task(tmp_path, task)
    assert (out.outcome, out.reason) == ("escalate", "loop"), out
    data, report = finish(run, root, out, task)
    assert data.verdict.label == "ESCALATE(loop)" and data.branch is None
    refs = subprocess.run(["git", "-C", str(root), "for-each-ref", "refs/heads/harness/"], capture_output=True,
                          text=True, check=True, env=_ENV).stdout
    assert refs == "" and "**Escalated: loop.**" in report and "git apply" in report
