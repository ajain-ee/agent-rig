import json
import subprocess
import sys

import pytest

from conftest import write_files
from harness.cli import main, run_command
from harness.loop import LoopOutcome

GOOD = "checks:\n  - {id: unit, run: 'uv run pytest -q', reports: {junit: unit.xml}}\n"


def last_run(home):
    (run,) = sorted((home / "runs").iterdir())
    events = [json.loads(x) for x in (run / "run.jsonl").read_text().splitlines()]
    return run, events


def go(monkeypatch, repo, *args, execute=None, budget=None):
    monkeypatch.chdir(repo)
    return run_command("add a health endpoint", list(args), execute=execute, budget=budget)


def test_declared_policy_starts(repo_factory, harness_home, monkeypatch, capsys):
    repo = repo_factory({".harness.yaml": GOOD})
    assert go(monkeypatch, repo) == 0
    run, events = last_run(harness_home)
    assert [e["event"] for e in events] == ["run.started", "policy.loaded", "run.ended"]
    assert events[1]["source"] == "declared" and events[1]["checks"] == [{"id": "unit", "source": "declared"}]
    assert events[2]["outcome"] == "started"
    report = (run / "report.md").read_text()
    assert "DECLARED" in report and "uv run pytest -q" in report
    assert run.name in capsys.readouterr().out


def test_inferred_pytest_starts_and_is_labelled(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({"pyproject.toml": "[project]\nname='x'\n"})
    assert go(monkeypatch, repo) == 0
    run, events = last_run(harness_home)
    assert events[1]["source"] == "inferred"
    assert "INFERRED" in (run / "report.md").read_text()


def test_empty_repo_escalates_no_checks(repo_factory, harness_home, monkeypatch, capsys):
    repo = repo_factory({"README": "x"})
    assert go(monkeypatch, repo) == 1
    run, events = last_run(harness_home)
    assert events[-1]["event"] == "run.ended" and events[-1]["reason"] == "no-checks"
    assert "ESCALATE(no-checks)" in (run / "report.md").read_text()
    assert "ESCALATE(no-checks)" in capsys.readouterr().out


def test_empty_checks_list_escalates_without_inference(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": "checks: []\n", "pyproject.toml": "x"})
    assert go(monkeypatch, repo) == 1
    run, events = last_run(harness_home)
    assert events[-1]["reason"] == "no-checks"
    assert [e["event"] for e in events] == ["run.started", "policy.loaded", "run.ended"]


def test_broken_policy_escalates_bad_policy(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": "checks: [unclosed\n", "pyproject.toml": "x"})
    assert go(monkeypatch, repo) == 1
    run, events = last_run(harness_home)
    assert [e["event"] for e in events] == ["run.started", "policy.invalid", "run.ended"]
    assert events[-1]["reason"] == "bad-policy"
    assert "Errors" in (run / "report.md").read_text()


def test_typo_key_escalates_bad_policy_and_names_key(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": GOOD + "protectd: [x]\n"})
    assert go(monkeypatch, repo) == 1
    run, _ = last_run(harness_home)
    assert "protectd" in (run / "report.md").read_text()


def test_working_tree_edit_notice_and_base_used(repo_factory, harness_home, monkeypatch, capsys):
    repo = repo_factory({".harness.yaml": GOOD})
    write_files(repo, {".harness.yaml": "checks: []\n"})
    assert go(monkeypatch, repo) == 0
    _, events = last_run(harness_home)
    assert "policy.notice" in [e["event"] for e in events]
    assert "differs from base" in capsys.readouterr().err


def test_may_change_flag_reaches_checks(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": GOOD})
    assert go(monkeypatch, repo, "--may-change", "tests/old/**") == 0


def test_not_a_git_repo_makes_no_run_folder(tmp_path, harness_home, monkeypatch, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert go(monkeypatch, plain) == 2
    assert not harness_home.exists() or not list(harness_home.rglob("run.jsonl"))
    assert "git repository" in capsys.readouterr().err


def test_repo_without_commit_makes_no_run_folder(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({"a": "b"}, commit=False)
    assert go(monkeypatch, repo) == 2
    assert not harness_home.exists() or not list(harness_home.rglob("run.jsonl"))


def test_empty_task_rejected(repo_factory, monkeypatch):
    monkeypatch.chdir(repo_factory({"a": "b"}))
    with pytest.raises(SystemExit) as e:
        main(["run", "   "])
    assert e.value.code == 2


def test_entry_point_module_runs(repo_factory, harness_home):
    repo = repo_factory({"README": "x"})       # no checks: ends before any VM is touched
    proc = subprocess.run([sys.executable, "-m", "harness.cli", "run", "t"], cwd=repo,
                          capture_output=True, text=True,
                          env={**__import__("os").environ, "HARNESS_HOME": str(harness_home)})
    assert proc.returncode == 1, proc.stderr
    assert "ESCALATE(no-checks)" in proc.stdout and "report:" in proc.stdout


def fake_execute(outcome):
    seen = {}

    def execute(run, pol, task, may_change, cwd, store, **kw):
        seen.update(task=task, checks=[c.id for c in pol.checks], base=run.base_sha, **kw)
        if callable(outcome):
            return outcome(run)
        return outcome
    execute.seen = seen
    return execute


def green_records(run, n=2, *, findings=(), evidence=None):
    """What the gate leaves in the run folder for a green iteration ``n`` (the verdict reads these)."""
    gate = {"n": n, "restored": [], "reran": [], "notes": [], "lockfile_changed": None, "intake_findings": [],
            "result": {"status": "green", "findings": list(findings), "failing_set": [],
                       "evidence_quality": evidence or {"unit": "per-test"}}}
    (run.path / f"gate-{n}.json").write_text(json.dumps(gate))
    (run.path / f"intake-{n}.json").write_text(json.dumps({"tree_sha": "t" * 40, "restored": [], "findings": []}))
    (run.path / f"patch-{n}.diff").write_text("diff\n")
    return LoopOutcome("gated", None, "green on 2", n, n, ("1: gate red: a", "2: gate green"))


@pytest.fixture
def fake_branch(monkeypatch):
    from harness import finalize
    from harness.branch import Branch
    calls = []

    def build(repo, run, **kw):
        calls.append(kw)
        return Branch("harness/add-a-health-endpoint", "c" * 40, kw["expected_tree"])
    monkeypatch.setattr(finalize, "build_branch", build)
    return calls


def test_a_clean_gated_run_is_pass_with_a_branch_and_exits_zero(repo_factory, harness_home, monkeypatch, capsys,
                                                               fake_branch):
    repo = repo_factory({".harness.yaml": GOOD})
    ex = fake_execute(green_records)
    assert go(monkeypatch, repo, execute=ex) == 0
    run, events = last_run(harness_home)
    assert events[-1]["outcome"] == "pass" and events[-1]["verdict"] == "PASS"
    assert [e["event"] for e in events if e["event"].startswith("branch.")] == ["branch.built"]
    assert fake_branch[0]["patch_n"] == 2 and fake_branch[0]["verdict_label"] == "PASS"
    report = (run / "report.md").read_text()
    assert "**Verdict:** PASS" in report and "harness/add-a-health-endpoint" in report
    assert "1: gate red: a" in report and "patch-2.diff" in report
    assert ex.seen["task"] == "add a health endpoint" and ex.seen["checks"] == ["unit"]
    assert "PASS" in capsys.readouterr().out


def test_a_gated_run_with_a_substantive_finding_is_pass_with_findings_and_still_exits_zero(
        repo_factory, harness_home, monkeypatch, fake_branch):
    repo = repo_factory({".harness.yaml": GOOD})
    finding = {"kind": "flaky", "severity": "non-blocking", "retryable": False, "subjects": ["t::a"],
               "message": "t::a is flaky", "check_id": "unit"}
    assert go(monkeypatch, repo, execute=fake_execute(lambda run: green_records(run, findings=[finding]))) == 0
    run, events = last_run(harness_home)
    assert events[-1]["verdict"] == "PASS-WITH-FINDINGS"
    assert "t::a is flaky" in (run / "report.md").read_text()
    assert fake_branch[0]["verdict_label"] == "PASS-WITH-FINDINGS"


def test_a_green_gate_whose_branch_cannot_be_built_is_infra_and_keeps_the_patch(
        repo_factory, harness_home, monkeypatch, capsys):
    from harness import finalize
    from harness.branch import BranchError

    def boom(repo, run, **kw):
        raise BranchError("the rebuilt tree X differs from the gated tree Y")
    monkeypatch.setattr(finalize, "build_branch", boom)
    repo = repo_factory({".harness.yaml": GOOD})
    assert go(monkeypatch, repo, execute=fake_execute(green_records)) == 1
    run, events = last_run(harness_home)
    assert events[-1]["verdict"] == "ESCALATE(infra)" and "branch.failed" in [e["event"] for e in events]
    report = (run / "report.md").read_text()
    assert "gate was green" in report and "differs from the gated tree" in report and "patch-2.diff" in report
    assert "PASS" not in capsys.readouterr().out


def test_a_gated_run_with_a_missing_record_is_infra(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": GOOD})
    assert go(monkeypatch, repo, execute=fake_execute(LoopOutcome("gated", None, "g", 1, 1))) == 1
    assert last_run(harness_home)[1][-1]["verdict"] == "ESCALATE(infra)"


def test_escalated_loop_exits_one_with_its_reason(repo_factory, harness_home, monkeypatch, capsys):
    repo = repo_factory({".harness.yaml": GOOD})
    ex = fake_execute(LoopOutcome("escalate", "loop", "same failing set", None, 2, ("2: gate red: a",)))
    assert go(monkeypatch, repo, execute=ex) == 1
    run, events = last_run(harness_home)
    assert events[-1]["reason"] == "loop" and "ESCALATE(loop)" in capsys.readouterr().out
    report = (run / "report.md").read_text()
    assert "same failing set" in report and "2: gate red: a" in report and "Escalated: loop" in report


def test_a_budget_escalation_exits_one(repo_factory, harness_home, monkeypatch, capsys):
    repo = repo_factory({".harness.yaml": GOOD})
    assert go(monkeypatch, repo, execute=fake_execute(LoopOutcome("escalate", "budget", "used up", None, 1))) == 1
    assert last_run(harness_home)[1][-1]["verdict"] == "ESCALATE(budget)"


def test_the_budget_flag_reaches_the_executor(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": GOOD})
    ex = fake_execute(LoopOutcome("escalate", "loop", "x", None, 1))
    go(monkeypatch, repo, execute=ex, budget=2.5)
    assert ex.seen["budget_usd"] == 2.5


def test_the_budget_comes_from_the_policy_then_the_default(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": GOOD + "paths:\n  standard: {budget_usd: 7}\n"})
    ex = fake_execute(LoopOutcome("escalate", "loop", "x", None, 1))
    go(monkeypatch, repo, execute=ex)
    assert ex.seen["budget_usd"] == 7.0


def test_the_default_budget_is_ten_dollars(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": GOOD})
    ex = fake_execute(LoopOutcome("escalate", "loop", "x", None, 1))
    go(monkeypatch, repo, execute=ex)
    assert ex.seen["budget_usd"] == 10.0


def test_a_budget_flag_that_is_too_small_is_a_usage_error_before_any_run_folder(
        repo_factory, harness_home, monkeypatch, capsys):
    repo = repo_factory({".harness.yaml": GOOD})
    ex = fake_execute(LoopOutcome("gated"))
    assert go(monkeypatch, repo, execute=ex, budget=0.1) == 2 and ex.seen == {}
    assert "--budget" in capsys.readouterr().err
    assert not harness_home.exists() or not list(harness_home.rglob("run.jsonl"))


def test_a_policy_budget_that_is_too_small_is_bad_policy_before_any_vm(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({".harness.yaml": GOOD + "paths:\n  standard: {budget_usd: 0.2}\n"})
    ex = fake_execute(LoopOutcome("gated"))
    assert go(monkeypatch, repo, execute=ex) == 1 and ex.seen == {}
    run, events = last_run(harness_home)
    assert events[-1]["verdict"] == "ESCALATE(bad-policy)" and "budget_usd" in (run / "report.md").read_text()


def test_the_cli_takes_a_budget_option():
    from harness.cli import build_parser
    assert build_parser().parse_args(["run", "t", "--budget", "3.5"]).budget == 3.5
    assert build_parser().parse_args(["run", "t"]).budget is None


def test_no_checks_never_reaches_the_executor(repo_factory, harness_home, monkeypatch):
    repo = repo_factory({"README": "x"})
    ex = fake_execute(LoopOutcome("gated"))
    assert go(monkeypatch, repo, execute=ex) == 1 and ex.seen == {}


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), RuntimeError("bug")])
def test_an_interrupted_or_crashed_run_still_writes_its_record(repo_factory, harness_home, monkeypatch, exc):
    repo = repo_factory({".harness.yaml": GOOD})

    def boom(*a, **kw):
        raise exc
    with pytest.raises(type(exc)):
        go(monkeypatch, repo, execute=boom)
    run, events = last_run(harness_home)
    assert events[-1]["event"] == "run.ended" and events[-1]["reason"] == "infra"
    assert (run / "report.md").exists()
