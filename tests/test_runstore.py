import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from harness import runstore
from harness.runstore import ReportCheck, ReportData
from harness.safefs import UnsafePathError

SHA = "a" * 40
T0 = datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc)


def lines(run):
    return [json.loads(x) for x in (run.path / "run.jsonl").read_text().splitlines()]


def test_store_root_override_and_default(tmp_path):
    assert runstore.store_root({"HARNESS_HOME": str(tmp_path)}) == tmp_path
    assert runstore.store_root({}).name == ".harness"


def test_run_id_format_and_sortable():
    a = runstore.generate_run_id(T0)
    b = runstore.generate_run_id(T0 + timedelta(seconds=1))
    assert runstore.RUN_ID_RE.match(a)
    assert a < b
    assert a != runstore.generate_run_id(T0)  # random suffix


def test_start_run_creates_folder_and_event(tmp_path):
    run = runstore.start_run(tmp_path / "home", "add a health endpoint", SHA, tmp_path)
    assert run.path.is_dir()
    assert run.path.parent.name == "runs"
    (ev,) = lines(run)
    assert ev["event"] == "run.started"
    assert ev["run_id"] == run.run_id and ev["base_sha"] == SHA
    assert ev["task"] == "add a health endpoint"
    assert ev["ts"].endswith("Z")


def test_run_ids_never_reused(tmp_path, monkeypatch):
    monkeypatch.setattr(runstore, "generate_run_id", lambda now=None: "20261225T120000Z-deadbeef")
    runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    with pytest.raises(FileExistsError):
        runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)


def test_symlinked_run_folder_refused(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "runs").mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    os.symlink(other, home / "runs" / "20261225T120000Z-deadbeef")
    monkeypatch.setattr(runstore, "generate_run_id", lambda now=None: "20261225T120000Z-deadbeef")
    with pytest.raises(UnsafePathError):
        runstore.start_run(home, "t", SHA, tmp_path)
    assert list(other.iterdir()) == []


def test_symlinked_runs_dir_refused(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    os.symlink(other, home / "runs")
    with pytest.raises(UnsafePathError):
        runstore.start_run(home, "t", SHA, tmp_path)
    assert list(other.iterdir()) == []


def test_log_is_append_only(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    first = (run.path / "run.jsonl").read_text()
    run.log("policy.notice", message="hi")
    text = (run.path / "run.jsonl").read_text()
    assert text.startswith(first)
    assert [e["event"] for e in lines(run)] == ["run.started", "policy.notice"]


def test_unknown_event_rejected(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    with pytest.raises(ValueError):
        run.log("made.up")


def test_task_with_newlines_stays_one_line(tmp_path):
    run = runstore.start_run(tmp_path / "home", "line1\nline2", SHA, tmp_path)
    assert len((run.path / "run.jsonl").read_text().splitlines()) == 1
    assert lines(run)[0]["task"] == "line1\nline2"


def test_end_no_checks_writes_log_and_report(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    run.end(ReportData(outcome="escalate", reason="no-checks", notes=["declare checks"]))
    last = lines(run)[-1]
    assert last["event"] == "run.ended" and last["reason"] == "no-checks"
    assert last["verdict"] == "ESCALATE(no-checks)"
    report = (run.path / "report.md").read_text()
    assert "ESCALATE(no-checks)" in report and run.run_id in report and SHA in report
    assert "declare checks" in report


def test_end_bad_policy_lists_errors(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    run.end(ReportData(outcome="escalate", reason="bad-policy", errors=["protectd: unknown key"]))
    report = (run.path / "report.md").read_text()
    assert "bad-policy" in report and "protectd: unknown key" in report


def test_end_policy_loaded_started(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    run.end(ReportData(outcome="started", policy_source="inferred", policy_hash="ab" * 32,
                       checks=[ReportCheck("pytest", "inferred", "uv run pytest -q")]))
    assert lines(run)[-1]["outcome"] == "started"
    report = (run.path / "report.md").read_text()
    assert "INFERRED" in report and "uv run pytest -q" in report and "ab" * 32 in report


def test_end_twice_refused(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    run.end(ReportData(outcome="started"))
    with pytest.raises(RuntimeError):
        run.end(ReportData(outcome="started"))


def test_symlinked_report_refused(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    victim = tmp_path / "victim"
    victim.write_text("keep")
    os.symlink(victim, run.path / "report.md")
    with pytest.raises(UnsafePathError):
        run.end(ReportData(outcome="started"))
    assert victim.read_text() == "keep"


def test_task_with_backticks_gets_longer_fence(tmp_path):
    run = runstore.start_run(tmp_path / "home", "```\ninjected\n```", SHA, tmp_path)
    run.end(ReportData(outcome="started"))
    report = (run.path / "report.md").read_text()
    assert "````\n```\ninjected\n```\n````" in report


def test_writer_and_loop_events_are_accepted_and_unknown_still_refused(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    for event in ("writer.started", "writer.session", "writer.patch", "loop.decision", "loop.ended"):
        run.log(event, n=1)
    assert [r["event"] for r in lines(run)][-5:] == ["writer.started", "writer.session", "writer.patch",
                                                      "loop.decision", "loop.ended"]
    with pytest.raises(ValueError):
        run.log("loop.bogus")


def test_gated_outcome_names_the_last_verified_patch(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    run.end(ReportData(outcome=runstore.OUTCOME_GATED, last_verified=2))
    last = lines(run)[-1]
    assert last["outcome"] == "gated" and last["reason"] is None and last["verdict"] == "GATED"
    assert "patch-2.diff" in (run.path / "report.md").read_text()


def test_no_change_is_a_reportable_reason(tmp_path):
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path)
    run.end(ReportData(outcome="escalate", reason="no-change"))
    assert lines(run)[-1]["verdict"] == "ESCALATE(no-change)"
    assert "no-change" in (run.path / "report.md").read_text()


def test_branch_events_are_accepted_and_the_run_remembers_when_it_started(tmp_path):
    from datetime import datetime, timezone
    t = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)
    run = runstore.start_run(tmp_path / "home", "t", SHA, tmp_path, now=lambda: t)
    run.log("branch.built", name="harness/x")
    run.log("branch.failed", reason="r")
    assert run.started_at == t and [r["event"] for r in lines(run)][-2:] == ["branch.built", "branch.failed"]


def test_pass_outcomes_have_their_own_labels():
    assert runstore.verdict_label(runstore.OUTCOME_PASS, None) == "PASS"
    assert runstore.verdict_label(runstore.OUTCOME_PASS_WITH_FINDINGS, None) == "PASS-WITH-FINDINGS"
