"""Spec: init-discover and the proof loop (check-discovery). Temporary repos, a fake `sbx`, a stubbed baseline."""

import io
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from conftest import git
from fakesbx import Behave
from test_discover_sources import FULL_LOCK, lock
from test_setup import healthy, set_check
from hostcat import approve
from harness import policy as policy_mod
from harness.cli import build_parser
from harness.discover import proof as proof_mod
from harness.discover.command import discover_command
from harness.discover.proposal import COMMENTED, DROPPED, LIVE, ProposedCheck
from harness.gate.baseline import BaselineInfra, BaselineResult
from harness.runstore import OUTCOME_DIAGNOSED
from harness.verdict.types import CheckOutcome, RunState, TestResult, TestStatus

PYPROJECT = "[project]\nname = 'x'\nversion = '0.1'\n"
JUSTFILE = "lint:\n  uv run ruff check .\n  uv run mypy llm\ntest:\n  uv run pytest -q\n"


def project(repo_factory, **extra):
    return repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": FULL_LOCK, "Justfile": JUSTFILE, **extra})


def outcome(cid, *, exit_code=0, tests=None, duration=3.0, state=RunState.EXITED):
    return CheckOutcome(cid, exit_code, state, duration, tests)


def results_of(*statuses):
    return tuple(TestResult(f"t{i}", s) for i, s in enumerate(statuses))


def baseline(outcomes):
    """A baseline_fn returning ``outcomes`` (by check id; a callable gets the check ids)."""
    calls = []

    def fn(adapter, repo, run, policy, checks, cache, *, tool_versions):
        ids = [c.spec.id for c in checks]
        calls.append(ids)
        if isinstance(outcomes, Exception):
            raise outcomes
        got = outcomes(ids) if callable(outcomes) else outcomes
        return BaselineResult({i: got[i] for i in ids}, False, "k")
    fn.calls = calls
    return fn


def go(tmp_path, repo, fn=None, *, ctx_fake=None, **kw):
    fake, ctx = ctx_fake or healthy()
    out = io.StringIO()
    code = discover_command(out, cwd=repo, ctx=ctx, store_root=tmp_path / "store", baseline_fn=fn, **kw)
    return code, out.getvalue(), fake


ALL_OK = {"lint": outcome("lint"), "types": outcome("types", duration=6), "unit": outcome("unit", tests=results_of(TestStatus.PASSED)),
          }


# -- parser and plain init -----------------------------------------------------------------------------------------

def test_the_flags_parse():
    a = build_parser().parse_args(["init", "--discover", "--no-model", "--budget", "2", "--write"])
    assert (a.discover, a.no_model, a.budget, a.write) == (True, True, 2.0, True)
    assert build_parser().parse_args(["init"]).discover is False


def test_plain_init_is_unchanged_and_starts_no_vm(repo_factory, tmp_path, capsys):
    from harness.cli import main
    repo = project(repo_factory)
    cwd = Path.cwd()
    try:
        import os
        os.chdir(repo)
        assert main(["init"]) in (0, 1)
    finally:
        os.chdir(cwd)
    assert "harness init\n" in capsys.readouterr().out


# -- no model --------------------------------------------------------------------------------------------------------

def test_no_model_proposes_the_justfile_checks_without_a_session(repo_factory, tmp_path):
    repo = project(repo_factory)
    fn = baseline(ALL_OK)
    code, out, fake = go(tmp_path, repo, fn, no_model=True)
    assert code == 0 and "proposed .harness.yaml" in out
    assert "claude" not in " ".join(" ".join(c) for c in fake.calls)       # no session, no model
    policy = policy_mod.validate_policy(policy_mod.parse_yaml(
        out.split("proposed .harness.yaml\n" + "-" * 60 + "\n")[1].split("\n" + "-" * 60)[0].encode()), "x")[0]
    assert {c.id for c in policy.checks} == {"lint", "types", "unit"}
    assert fn.calls == [["lint", "types", "unit"]]
    assert "Justfile, recipe lint" in out and "no model used" in out and "run folder:" in out


def test_without_write_the_working_tree_is_unchanged_and_nothing_is_staged(repo_factory, tmp_path):
    repo = project(repo_factory)
    go(tmp_path, repo, baseline(ALL_OK), no_model=True)
    assert git(repo, "status", "--porcelain") == "" and not (repo / ".harness.yaml").exists()


def test_write_creates_the_files_and_runs_no_git(repo_factory, tmp_path):
    repo = project(repo_factory)
    head = git(repo, "rev-parse", "HEAD")
    code, out, _ = go(tmp_path, repo, baseline(ALL_OK), no_model=True, write=True)
    assert code == 0 and (repo / ".harness.yaml").is_file() and (repo / "AGENTS.md").is_file()
    assert "wrote .harness.yaml" in out and "git add .harness.yaml AGENTS.md" in out
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "diff", "--cached", "--name-only") == ""
    assert (repo / "AGENTS.md").read_text().startswith("<!-- Proposed by")


def test_an_existing_agents_md_is_kept(repo_factory, tmp_path):
    repo = project(repo_factory, **{"AGENTS.md": "mine\n"})
    code, out, _ = go(tmp_path, repo, baseline(ALL_OK), no_model=True, write=True)
    assert "kept: AGENTS.md already exists" in out and (repo / "AGENTS.md").read_text() == "mine\n"


def test_an_existing_policy_refuses_and_exits_1(repo_factory, tmp_path):
    repo = project(repo_factory, **{".harness.yaml": "checks: []\n"})
    code, out, fake = go(tmp_path, repo, baseline(ALL_OK), no_model=True)
    assert code == 1 and "already exists" in out and "harness doctor" in out and not fake.commands("create")


def test_a_policy_in_the_working_tree_also_refuses(repo_factory, tmp_path):
    repo = project(repo_factory)
    (repo / ".harness.yaml").write_text("checks: []\n")
    code, out, _ = go(tmp_path, repo, baseline(ALL_OK), no_model=True)
    assert code == 1 and "already exists" in out


def test_no_lock_or_no_pyproject_refuses(repo_factory, tmp_path):
    assert go(tmp_path, repo_factory({"pyproject.toml": PYPROJECT, "Justfile": JUSTFILE}), no_model=True)[0] == 1
    assert go(tmp_path, repo_factory({"Justfile": JUSTFILE}), no_model=True)[0] == 1


def test_no_live_check_exits_1_with_the_reasons(repo_factory, tmp_path):
    repo = repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": lock("attrs"), "Justfile": JUSTFILE})
    code, out, fake = go(tmp_path, repo, no_model=True)
    assert code == 1 and "no live check" in out and not fake.commands("create")
    assert "not in uv.lock: the VM would not install `ruff`" in out


def test_budget_must_be_above_the_minimum(repo_factory, tmp_path):
    code, out, _ = go(tmp_path, project(repo_factory), baseline(ALL_OK), budget=0.1)
    assert code == 2 and "--budget" in out


# -- machine layer -----------------------------------------------------------------------------------------------

def broken():
    fake, ctx = healthy()
    set_check(fake, "daemon", status="fail", message="not running")
    return fake, ctx


def test_a_failing_machine_layer_still_gives_the_no_model_proposal_with_no_vm(repo_factory, tmp_path):
    fn = baseline(ALL_OK)
    code, out, fake = go(tmp_path, project(repo_factory), fn, no_model=True, ctx_fake=broken())
    assert code == 0 and fn.calls == [] and not fake.commands("create")
    assert "baseline not run: `" in out and "baseline not run" in out


def test_a_failing_machine_layer_stops_the_model_pass_before_any_vm(repo_factory, tmp_path):
    fn = baseline(ALL_OK)
    code, out, fake = go(tmp_path, project(repo_factory), fn, ctx_fake=broken(),
                         model_fn=lambda **kw: pytest.fail("no model pass"))
    assert code == 1 and "stopped before any VM was created" in out and "--no-model" in out
    assert not fake.commands("create") and fn.calls == []


# -- the proof loop ------------------------------------------------------------------------------------------------

def test_the_run_folder_is_diagnosed(repo_factory, tmp_path):
    go(tmp_path, project(repo_factory), baseline(ALL_OK), no_model=True)
    (folder,) = list((tmp_path / "store" / "runs").iterdir())
    report = (folder / "report.md").read_text()
    assert "DIAGNOSED" in report and "harness init --discover" in (folder / "run.jsonl").read_text()


def test_already_failing_is_kept_and_flagged(repo_factory, tmp_path):
    got = {**ALL_OK, "unit": outcome("unit", exit_code=1, tests=results_of(TestStatus.PASSED, TestStatus.FAILED, TestStatus.FAILED))}
    code, out, _ = go(tmp_path, project(repo_factory), baseline(got), no_model=True)
    assert code == 0 and "1 of 3 tests" not in out and "2 of 3 tests already fail" in out
    assert "  - id: unit" in out and "WARNING: it already fails" in out


def test_cannot_run_is_written_commented_out_with_the_reason(repo_factory, tmp_path):
    got = {**ALL_OK, "types": outcome("types", exit_code=127)}
    code, out, _ = go(tmp_path, project(repo_factory), baseline(got), no_model=True)
    body = out.split("proposed .harness.yaml")[1]
    assert code == 0 and "# NOT ENABLED `types`" in body and "# - id: types" in body
    assert "\n  - id: types" not in body and "was not found in the sandbox" in body


def test_zero_tests_is_dropped_with_a_note(repo_factory, tmp_path):
    got = {**ALL_OK, "unit": outcome("unit", tests=())}
    code, out, _ = go(tmp_path, project(repo_factory), baseline(got), no_model=True)
    body = out.split("proposed .harness.yaml")[1]
    assert "\n  - id: unit" not in body and "#   - unit: ran zero tests" in body


def test_too_fast_is_kept_and_flagged(repo_factory, tmp_path):
    got = {**ALL_OK, "lint": outcome("lint", duration=0.2)}
    code, out, _ = go(tmp_path, project(repo_factory), baseline(got), no_model=True)
    assert "  - id: lint" in out and "finished in under a second" in out


def test_a_check_the_engine_cannot_use_is_named_and_the_baseline_runs_again_without_it(repo_factory, tmp_path):
    def fn_factory():
        state = {"n": 0}

        def fn(adapter, repo, run, policy, checks, cache, *, tool_versions):
            ids = [c.spec.id for c in checks]
            state["n"] += 1
            if "types" in ids:
                raise BaselineInfra("baseline is not usable: types: timed out at baseline too")
            return BaselineResult({i: ALL_OK[i] for i in ids}, False, "k")
        return fn
    code, out, _ = go(tmp_path, project(repo_factory), fn_factory(), no_model=True)
    body = out.split("proposed .harness.yaml")[1]
    assert code == 0 and "# NOT ENABLED `types`" in body and "\n  - id: lint" in body and "\n  - id: unit" in body


def test_an_install_failure_keeps_the_proposal_and_says_the_baseline_did_not_run(repo_factory, tmp_path):
    fn = baseline(BaselineInfra("baseline install failed: install exited 2: 403 Forbidden"))
    code, out, _ = go(tmp_path, project(repo_factory), fn, no_model=True)
    assert code == 0 and "baseline did not run: baseline install failed" in out and "  - id: lint" in out


def test_the_real_baseline_over_a_fake_sbx_with_every_check_passing(repo_factory, tmp_path):
    repo = repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": FULL_LOCK, "Justfile": "lint:\n  ruff check .\n  mypy x\n"})
    fake, ctx = healthy()
    fake.then(Behave(), Behave(), Behave(seconds=2), Behave(seconds=3), Behave(seconds=2), Behave(seconds=3))
    approve(tmp_path / "store")
    out = io.StringIO()
    code = discover_command(out, cwd=repo, ctx=ctx, store_root=tmp_path / "store", no_model=True)
    text = out.getvalue()
    assert code == 0 and text.count("exits 0 in") >= 2 and "\n  - id: lint" in text and "\n  - id: types" in text
    assert fake.commands("create") and not fake.vms


# -- classification of one outcome (unit) --------------------------------------------------------------------------

@pytest.mark.parametrize("o,kind", [
    (outcome("a"), proof_mod.OK),
    (outcome("a", duration=0.3), proof_mod.TOO_FAST),
    (outcome("a", exit_code=1), proof_mod.ALREADY_FAILING),
    (outcome("a", exit_code=127), proof_mod.CANNOT_RUN),
    (outcome("a", exit_code=None, state=RunState.TIMED_OUT), proof_mod.CANNOT_RUN),
    (outcome("a", exit_code=None, state=RunState.SANDBOX_DIED), proof_mod.CANNOT_RUN),
    (outcome("a", tests=()), proof_mod.NO_TESTS),
    (outcome("a", tests=results_of(TestStatus.PASSED, TestStatus.SKIPPED)), proof_mod.OK),
    (outcome("a", exit_code=1, tests=results_of(TestStatus.ERROR)), proof_mod.ALREADY_FAILING),
    (outcome("a", exit_code=1, tests=results_of(TestStatus.PASSED)), proof_mod.ALREADY_FAILING),
])
def test_classify_outcome(o, kind):
    assert proof_mod.classify_outcome(o).kind == kind


# -- the model pass through the command -------------------------------------------------------------------------------

from harness.discover.command import ModelResult


def test_a_model_result_replaces_the_deterministic_checks_and_shows_the_cost(repo_factory, tmp_path):
    seen = {}

    def model_fn(**kw):
        seen.update(kw)
        c = ProposedCheck("lint", "uv run --no-sync ruff check .", source="the model pass", baseline="ok: exits 0 (1s)")
        return ModelResult([c], "uv sync --frozen", ("pypi.org",), "# Project\n", 0.4321, ["a note"])
    repo = project(repo_factory)
    fn = baseline(ALL_OK)
    code, out, fake = go(tmp_path, repo, fn, model_fn=model_fn, write=True)
    assert code == 0 and seen["budget_usd"] == 1.0 and [c.id for c in seen["checks"]] == ["lint", "types", "unit"]
    assert "$0.4321" in out and "the model pass" in out and fn.calls == []         # the model pass proved it itself
    assert (repo / "AGENTS.md").read_text().startswith("<!-- Proposed by `harness init --discover`")
    assert "#   - note: a note" in (repo / ".harness.yaml").read_text()


def test_a_model_pass_that_gives_nothing_falls_back_to_the_deterministic_proof(repo_factory, tmp_path):
    fn = baseline(ALL_OK)
    code, out, _ = go(tmp_path, project(repo_factory), fn, model_fn=lambda **kw: ModelResult(None, notes=["gave up"]))
    assert code == 0 and fn.calls == [["lint", "types", "unit"]] and "gave up" in out


def test_an_invalid_final_proposal_is_never_shown_or_written(repo_factory, tmp_path):
    def model_fn(**kw):
        dup = [ProposedCheck("a", "make x"), ProposedCheck("a", "make y")]
        return ModelResult(dup, "uv sync --frozen", ("pypi.org",))
    repo = project(repo_factory)
    code, out, _ = go(tmp_path, repo, baseline(ALL_OK), model_fn=model_fn, write=True)
    assert code == 2 and "internal error" in out and "proposed .harness.yaml" not in out
    assert not (repo / ".harness.yaml").exists()


def test_the_budget_flag_reaches_the_model_pass(repo_factory, tmp_path):
    seen = {}
    go(tmp_path, project(repo_factory), baseline(ALL_OK), budget=2.5,
       model_fn=lambda **kw: seen.update(kw) or ModelResult(None))
    assert seen["budget_usd"] == 2.5
