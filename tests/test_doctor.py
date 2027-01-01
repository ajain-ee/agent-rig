"""Spec: harness-doctor, machine and repo layers (temporary repositories, a fake `sbx`)."""

import io
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from conftest import commit_all, git, write_files
from test_repo_scan import LOCK, PYPROJECT
from test_setup import healthy
from hostcat import approve, open_gate
from harness import doctor
from harness.doctor import command_tools, doctor_command, repo_layer
from harness.repo_scan import scan
from harness.sandbox.setup import Status

GOOD = ("checks:\n  - {id: unit, run: 'uv run --no-sync pytest -q --junitxml=$HARNESS_OUT/unit.xml', "
        "reports: {junit: unit.xml}}\ninstall: uv sync --frozen\nnetwork:\n  registries: [pypi.org, files.pythonhosted.org]\n")


def uv(repo_factory, **extra):
    return repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": LOCK, "tests/test_a.py": "def test_a(): pass\n", **extra})


def by(lines):
    return {l.name: l.result for l in lines}


def findings(repo):
    return by(repo_layer(scan(repo)))


def run_doctor(repo, **kw):
    fake, ctx = healthy()
    out = io.StringIO()
    code = doctor_command(out, cwd=repo, ctx=ctx, **kw)
    return code, out.getvalue(), fake


# -- reading check commands -------------------------------------------------------------------------------------

@pytest.mark.parametrize("command,expected", [
    ("uv run --no-sync pytest -q", [("uv", False), ("pytest", True)]),
    ("env CI=1 uv run --no-sync pytest -q", [("uv", False), ("pytest", True)]),
    (".venv/bin/pytest -q tests", [("pytest", True)]),
    ("CI=1 pytest", [("pytest", False)]),
    ("npm test", [("npm", False)]),
    ("make lint && go test ./...", [("make", False), ("go", False)]),
    ("uv run --python 3.12 --with x pytest", [("uv", False), ("pytest", True)]),
    ("./scripts/test.sh", []),
    ("./mvnw -q test", [("mvn", False)]),
    ("echo hi | jq .", [("echo", False), ("jq", False)]),
    ("pytest 'unclosed", [("pytest", False)]),
    ("", []),
])
def test_command_tools(command, expected):
    assert command_tools(command) == expected


# -- repo findings ----------------------------------------------------------------------------------------------

def test_all_clear_for_a_declared_uv_project(repo_factory):
    repo = uv(repo_factory, **{".harness.yaml": GOOD, "AGENTS.md": "# a\n"})
    got = findings(repo)
    assert {n: r.status for n, r in got.items()} == {
        "git": Status.PASS, "uncommitted": Status.PASS, "policy": Status.PASS, "checks": Status.PASS,
        "evidence": Status.PASS, "stack": Status.PASS, "install": Status.PASS, "lockfile": Status.PASS,
        "sources": Status.PASS, "structure": Status.PASS, "briefing": Status.PASS, "docker": Status.PASS}


def test_outside_a_repository_only_git_is_reported_and_fails(tmp_path):
    got = findings(tmp_path / "nowhere")
    assert list(got) == ["git"] and got["git"].status is Status.FAIL and "git init" in got["git"].hint


def test_uncommitted_policy_warns_that_a_run_reads_the_commit(repo_factory):
    repo = uv(repo_factory)
    write_files(repo, {".harness.yaml": GOOD})
    r = findings(repo)["uncommitted"]
    assert r.status is Status.WARN and ".harness.yaml (new)" in r.message and "commit" in r.hint


def test_an_invalid_policy_fails_with_the_errors_and_skips_dependents(repo_factory):
    got = findings(repo_factory({".harness.yaml": "bogus: 1\ncheckz: []\n"}))
    assert got["policy"].status is Status.FAIL and "bogus" in got["policy"].message
    assert got["checks"].status is Status.SKIP and got["stack"].status is Status.SKIP


def test_no_checks_fails_and_points_at_init(repo_factory):
    got = findings(repo_factory({"README": "x"}))
    assert got["checks"].status is Status.FAIL and "init" in got["checks"].hint and "ESCALATE(no-checks)" in got["checks"].message


def test_inferred_checks_warn_about_exit_code_evidence(repo_factory):
    got = findings(uv(repo_factory))
    assert got["checks"].status is Status.WARN and "PASS-WITH-FINDINGS" in got["checks"].message
    assert got["evidence"].status is Status.SKIP and got["install"].status is Status.PASS


def test_inferred_pytest_without_pytest_in_the_lock_warns_the_baseline_will_fail(repo_factory):
    lock = LOCK.replace('name = "pytest"', 'name = "other"')
    got = findings(repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": lock}))
    assert got["checks"].status is Status.WARN and "does not contain pytest" in got["checks"].message and "uv lock" in got["checks"].hint


def test_a_declared_check_without_a_report_warns_with_the_exact_fix(repo_factory):
    repo = uv(repo_factory, **{".harness.yaml": "checks:\n  - {id: unit, run: 'uv run --no-sync pytest -q'}\n"})
    r = findings(repo)["evidence"]
    assert r.status is Status.WARN and "unit" in r.message
    assert "--junitxml=$HARNESS_OUT/unit.xml" in r.hint and "reports: {junit: unit.xml}" in r.hint


@pytest.mark.parametrize("run,expected,word", [
    ("npm test", Status.FAIL, "npm"), ("go test ./...", Status.FAIL, "go"), ("bazel test //...", Status.WARN, "bazel"),
    ("env CI=1 uv run --no-sync pytest -q", Status.PASS, None), (".venv/bin/pytest -q", Status.PASS, None),
    ("make test", Status.PASS, None)])
def test_stack_judges_the_real_program(repo_factory, run, expected, word):
    repo = repo_factory({".harness.yaml": f"checks:\n  - id: unit\n    run: {run!r}\n"})
    r = findings(repo)["stack"]
    assert r.status is expected and (word is None or f"`{word}`" in r.message)


def test_a_missing_tool_in_the_install_is_found_too(repo_factory):
    repo = repo_factory({".harness.yaml": "checks:\n  - {id: u, run: make test}\ninstall: npm ci\n"})
    r = findings(repo)["stack"]
    assert r.status is Status.FAIL and "the install runs `npm`" in r.message


def test_an_install_without_registries_warns(repo_factory):
    repo = uv(repo_factory, **{".harness.yaml": "checks:\n  - {id: u, run: make test}\ninstall: uv sync --frozen\n"})
    r = findings(repo)["install"]
    assert r.status is Status.WARN and "403" in r.message and "registries" in r.hint


def test_pyproject_without_a_lockfile_warns(repo_factory):
    got = findings(repo_factory({"pyproject.toml": PYPROJECT}))
    assert got["lockfile"].status is Status.WARN and "uv lock" in got["lockfile"].hint and got["install"].message == "no install step"


def test_a_git_dependency_warns_and_names_it(repo_factory):
    lock = LOCK + '\n[[package]]\nname = "dep"\nversion = "1"\nsource = { git = "https://github.com/o/dep" }\n'
    r = findings(repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": lock}))["sources"]
    assert r.status is Status.WARN and "dep: git https://github.com/o/dep" in r.message and "vendor" in r.hint


def test_symlinks_and_submodules_warn(repo_factory):
    repo = uv(repo_factory)
    os.symlink("pyproject.toml", repo / "link")
    commit_all(repo)
    r = findings(repo)["structure"]
    assert r.status is Status.WARN and "1 symlink(s) (link)" in r.message


def test_no_agents_md_warns_and_suggests_init(repo_factory):
    r = findings(uv(repo_factory))["briefing"]
    assert r.status is Status.WARN and "init" in r.hint


def test_docker_use_is_noted_with_the_hosts(repo_factory):
    r = findings(uv(repo_factory, **{"docker-compose.yml": "x: 1\n"}))["docker"]
    assert r.status is Status.PASS and "registry-1.docker.io" in r.message and "docker-compose.yml" in r.message


def test_a_cut_short_scan_is_a_size_warning(repo_factory, monkeypatch):
    from harness import repo_scan
    monkeypatch.setattr(repo_scan, "MAX_TREE_ENTRIES", 2)
    r = findings(uv(repo_factory))["size"]
    assert r.status is Status.WARN and "stopped after 2 entries" in r.message


def test_hostile_text_in_findings_is_made_printable(repo_factory):
    repo = repo_factory({".harness.yaml": "checks:\n  - id: u\n    run: \"echo \\x1b[31m\"\nzzz\x1b[2J: 1\n"})
    text = "\n".join(r.message for r in findings(repo).values())
    assert "\x1b" not in text


# -- machine layer, rendering, exit codes -----------------------------------------------------------------------

def test_the_default_machine_layer_skips_the_vm_and_the_model(repo_factory):
    code, out, fake = run_doctor(uv(repo_factory, **{".harness.yaml": GOOD, "AGENTS.md": "x"}))
    assert "smoke-test" not in out and "model-canary" not in out
    assert not [c for c in fake.calls if c[1] in ("create", "exec", "run")] and not fake.vms
    assert code == 0 and "ready" in out.splitlines()[-1]


def test_full_runs_the_same_checks_as_setup(repo_factory):
    from harness.sandbox.setup import REGISTRY
    code, out, fake = run_doctor(uv(repo_factory, **{".harness.yaml": GOOD, "AGENTS.md": "x"}), full=True)
    assert all(c.name in out for c in REGISTRY)


def test_a_failure_gives_exit_one_and_the_next_step_names_the_first_fix(repo_factory):
    code, out, _ = run_doctor(repo_factory({".harness.yaml": "bogus: 1\n"}))
    last = out.splitlines()[-1]
    assert code == 1 and last.startswith("next: fix `policy`") and "FAIL  policy" in out


def test_outside_a_repo_the_machine_section_still_prints(tmp_path):
    code, out, _ = run_doctor(tmp_path / "nowhere")
    assert code == 1 and "machine:" in out and "FAIL  git" in out and "PASS  sbx" in out


def test_a_machine_failure_alone_makes_exit_one(repo_factory):
    from test_setup import set_check
    fake, ctx = healthy()
    set_check(fake, "authentication", status="fail", message="not logged in")
    out = io.StringIO()
    repo = uv(repo_factory, **{".harness.yaml": GOOD, "AGENTS.md": "x"})
    assert doctor_command(out, cwd=repo, ctx=ctx) == 1 and "FAIL  login" in out.getvalue()


def test_the_next_step_points_at_init_when_only_the_inferred_level_is_missing(repo_factory):
    _, out, _ = run_doctor(uv(repo_factory))
    assert out.splitlines()[-1].startswith("next: run `harness init`") and "checks" in out.splitlines()[-1]


def test_every_warning_and_failure_has_a_fix_line(repo_factory):
    _, out, _ = run_doctor(uv(repo_factory))
    lines = out.splitlines()
    for i, l in enumerate(lines):
        if l.lstrip().startswith(("WARN", "FAIL")):
            assert lines[i + 1].strip().startswith("fix:"), l


def test_doctor_writes_nothing_to_the_repository(repo_factory):
    repo = uv(repo_factory)
    write_files(repo, {"scratch.txt": "x"})
    before = (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"), sorted(p.name for p in repo.iterdir()))
    run_doctor(repo)
    assert (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"), sorted(p.name for p in repo.iterdir())) == before


def test_the_cli_has_a_doctor_command_with_flags():
    from harness.cli import build_parser
    a = build_parser().parse_args(["doctor", "--full", "--baseline"])
    assert (a.command, a.full, a.baseline) == ("doctor", True, True)


# -- baseline layer ------------------------------------------------------------------------------------------------

import json

from harness.gate.baseline import BaselineCache, BaselineInfra, BaselineResult, baseline_key, stability_part
from harness.gate.gate import runnable_checks
from harness.gate.prelude import PRELUDE_VERSION
from harness.recipe import build_spec
from harness.verdict.types import CheckOutcome, TestResult, TestStatus


def outcome(cid="unit", *, exit_code=0, tests=None, duration=3.0):
    return CheckOutcome(cid, exit_code, duration=duration, tests=tests)


def stub(result=None, *, raises=None, calls=None):
    def fn(adapter, repo, run, policy, checks, cache, *, tool_versions):
        if calls is not None:
            calls.append((run.run_id, [c.spec.id for c in checks]))
        if raises:
            raise raises
        return result
    return fn


def baseline_doctor(tmp_path, repo, fn, **kw):
    fake, ctx = healthy()
    out = io.StringIO()
    code = doctor_command(out, cwd=repo, ctx=ctx, baseline=True, store_root=tmp_path / "store", baseline_fn=fn, **kw)
    return code, out.getvalue(), fake


def ready(repo_factory):
    return uv(repo_factory, **{".harness.yaml": GOOD, "AGENTS.md": "x"})


def results_of(*statuses):
    return tuple(TestResult(f"t{i}", s) for i, s in enumerate(statuses))


def test_a_passing_baseline_shows_install_checks_and_the_cache(repo_factory, tmp_path):
    repo = ready(repo_factory)
    res = BaselineResult({"unit": outcome(tests=results_of(TestStatus.PASSED, TestStatus.PASSED))}, False, "k")
    code, out, _ = baseline_doctor(tmp_path, repo, stub(res))
    assert code == 0 and "baseline:" in out
    assert "PASS  install" in out and "`uv sync --frozen` succeeded" in out
    assert "check unit" in out and "2 test(s) pass (3s, per-test)" in out
    assert "a following `harness run` reuses it" in out and "run folder" in out


def test_the_baseline_creates_a_diagnosed_run_folder_with_the_findings(repo_factory, tmp_path):
    repo = ready(repo_factory)
    calls = []
    res = BaselineResult({"unit": outcome(tests=results_of(TestStatus.PASSED))}, False, "k")
    baseline_doctor(tmp_path, repo, stub(res, calls=calls))
    (run,) = (tmp_path / "store" / "runs").iterdir()
    events = [json.loads(l) for l in (run / "run.jsonl").read_text().splitlines()]
    assert events[0]["task"] == "harness doctor" and events[-1]["outcome"] == "diagnosed"
    report = (run / "report.md").read_text()
    assert "DIAGNOSED" in report and "baseline/install" in report and "repo/policy" in report
    assert calls == [(run.name, ["unit"])]


def test_an_install_failure_fails_with_the_excerpt_and_shows_no_check_lines(repo_factory, tmp_path):
    repo = ready(repo_factory)
    boom = BaselineInfra("baseline install failed: install exited 2: 403 Forbidden\nhosts blocked: files.pythonhosted.org")
    code, out, _ = baseline_doctor(tmp_path, repo, stub(raises=boom))
    assert code == 1 and "FAIL  install" in out and "files.pythonhosted.org" in out and "check unit" not in out
    assert "network.registries" in out and out.splitlines()[-1].startswith("next: fix `install`")


def test_already_failing_tests_are_a_warning_with_the_count(repo_factory, tmp_path):
    repo = ready(repo_factory)
    res = BaselineResult({"unit": outcome(exit_code=1, tests=results_of(TestStatus.PASSED, TestStatus.FAILED, TestStatus.ERROR))}, False, "k")
    code, out, _ = baseline_doctor(tmp_path, repo, stub(res))
    assert code == 0 and "WARN  check unit" in out and "2 of 3 test(s) already fail" in out and "a gate compares against them" in out


def test_an_exit_code_only_check_that_fails_at_base_warns(repo_factory, tmp_path):
    repo = uv(repo_factory)                       # inferred: exit-code evidence only
    res = BaselineResult({"pytest": outcome("pytest", exit_code=1)}, False, "k")
    code, out, _ = baseline_doctor(tmp_path, repo, stub(res))
    assert "exits 1 at the base commit" in out and "exit-only" in out


def test_a_baseline_infrastructure_error_fails_and_names_the_engine_message(repo_factory, tmp_path):
    repo = ready(repo_factory)
    code, out, _ = baseline_doctor(tmp_path, repo, stub(raises=BaselineInfra("baseline is not usable: unit: report missing")))
    assert code == 1 and "FAIL  baseline" in out and "report missing" in out


def test_a_sandbox_error_is_a_failure_not_a_crash(repo_factory, tmp_path):
    from harness.sandbox.base import SandboxError
    code, out, _ = baseline_doctor(tmp_path, ready(repo_factory), stub(raises=SandboxError("daemon gone")))
    assert code == 1 and "the sandbox failed: daemon gone" in out and "harness setup" in out


def test_the_baseline_is_skipped_when_a_run_could_not_start_and_no_vm_is_made(repo_factory, tmp_path):
    calls = []
    code, out, fake = baseline_doctor(tmp_path, repo_factory({".harness.yaml": "bogus: 1\n"}), stub(calls=calls))
    assert code == 1 and "SKIP  baseline" in out and "`policy` fails" in out
    assert calls == [] and not fake.vms and not (tmp_path / "store" / "runs").exists()


def test_a_machine_failure_also_skips_it(repo_factory, tmp_path):
    from test_setup import set_check
    fake, ctx = healthy()
    set_check(fake, "authentication", status="fail", message="not logged in")
    out, calls = io.StringIO(), []
    code = doctor_command(out, cwd=ready(repo_factory), ctx=ctx, baseline=True, store_root=tmp_path / "s", baseline_fn=stub(calls=calls))
    assert code == 1 and "`login` fails" in out.getvalue() and calls == []


def test_no_checks_skips_it_without_a_run_folder(repo_factory, tmp_path):
    code, out, _ = baseline_doctor(tmp_path, repo_factory({"README": "x"}), stub())
    assert "SKIP  baseline" in out and not (tmp_path / "store" / "runs").exists()


def test_without_the_flag_nothing_runs_and_no_run_folder_exists(repo_factory, tmp_path):
    fake, ctx = healthy()
    out = io.StringIO()
    doctor_command(out, cwd=ready(repo_factory), ctx=ctx, store_root=tmp_path / "s", baseline_fn=stub(raises=AssertionError("no")))
    assert "baseline:" not in out.getvalue() and not (tmp_path / "s").exists()


def test_a_cached_baseline_is_reused_and_creates_no_vm(repo_factory, tmp_path):
    repo = ready(repo_factory)
    facts = scan(repo)
    policy = facts.effective_policy
    fake, ctx = healthy()
    from harness.sandbox.sbx import SbxAdapter
    tv = SbxAdapter(ctx.runner, sbx=ctx.sbx).tool_version()
    cache = BaselineCache(tmp_path / "store")
    spec = build_spec(policy, facts.root, facts.base_sha, hosts=open_gate(tmp_path / "store"))
    cache.put(baseline_key(facts.base_sha, policy.sha256, policy.install, tv, root=policy.root,
                           stability=stability_part(runnable_checks(policy)), recipe_digest=spec.digest,
                           prelude_version=PRELUDE_VERSION),
              {"unit": outcome(tests=results_of(TestStatus.PASSED))})
    out = io.StringIO()
    vms_before = len([c for c in fake.calls if c[1] == "create"])
    code = doctor_command(out, cwd=repo, ctx=ctx, baseline=True, store_root=tmp_path / "store")
    text = out.getvalue()
    assert code == 0 and "cached baseline reused" in text and "1 test(s) pass" in text
    assert len([c for c in fake.calls if c[1] == "create"]) == vms_before and not fake.vms


def test_no_injector_or_writer_is_involved(repo_factory, tmp_path, monkeypatch):
    import harness.orchestrate as orch
    monkeypatch.setattr(orch, "model_injector", lambda **k: pytest.fail("the injector must not start"))
    res = BaselineResult({"unit": outcome(tests=results_of(TestStatus.PASSED))}, False, "k")
    code, _, _ = baseline_doctor(tmp_path, ready(repo_factory), stub(res))
    assert code == 0
    import harness.doctor as d
    src = Path(d.__file__).read_text()
    assert "model_injector" not in src and "run_loop" not in src and "writer_vm" not in src


# -- opt-in: a real VM (HARNESS_SBX_TESTS=1), no model tokens ------------------------------------------------------

@pytest.mark.sbx
@pytest.mark.skipif(os.environ.get("HARNESS_SBX_TESTS") != "1", reason="HARNESS_SBX_TESTS=1 creates VMs")
def test_doctor_baseline_on_the_tiny_uv_project_passes_with_the_inferred_registries(tmp_path, harness_home):
    import shutil
    import subprocess
    from conftest import _ENV
    from harness.sandbox.sbx import SbxAdapter, SubprocessRunner
    real = Path.home() / ".harness" / "credentials" / "anthropic-oauth"
    if not real.is_file():
        pytest.skip("no stored credential: the machine layer would fail and skip the baseline")
    (harness_home / "credentials").mkdir(parents=True, mode=0o700)
    (harness_home / "credentials" / "anthropic-oauth").write_bytes(real.read_bytes())
    os.chmod(harness_home / "credentials" / "anthropic-oauth", 0o600)
    src = Path(__file__).parent / "fixtures" / "uvproj"
    proj = tmp_path / "proj"
    shutil.copytree(src, proj, ignore=shutil.ignore_patterns("README.md", ".venv"))
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=proj, check=True, env=_ENV)
    commit_all(proj)
    approve(harness_home)
    out = io.StringIO()
    ad = SbxAdapter(SubprocessRunner())
    before = set(ad.list_names("harness-"))
    code = doctor_command(out, cwd=proj, baseline=True, store_root=harness_home)
    text = out.getvalue()
    assert set(ad.list_names("harness-")) == before                  # no VM left behind
    assert "PASS  install" in text and "FAIL" not in text.split("baseline:")[1], text
    assert "check pytest" in text and code == 0


# -- S11: the new policy keys ---------------------------------------------------------------------------------

def test_a_bad_stability_key_fails_the_policy_line(repo_factory):
    bad = "checks:\n  - {id: unit, run: pytest, reports: {junit: u.xml}, stability: {max_runs: 9}}\n"
    got = findings(repo_factory({".harness.yaml": bad}))
    assert got["policy"].status is Status.FAIL and "max_runs" in got["policy"].message and "cap of 5" in got["policy"].message


def test_an_unsafe_report_pattern_fails_the_policy_line(repo_factory):
    bad = "checks:\n  - {id: unit, run: mvn test, reports: {junit: ['../x/*.xml']}}\n"
    got = findings(repo_factory({".harness.yaml": bad}))
    assert got["policy"].status is Status.FAIL and "unit" in got["policy"].message


def test_a_check_with_no_report_warns(repo_factory):
    text = "checks:\n  - {id: unit, run: mvn test}\n"
    got = findings(repo_factory({".harness.yaml": text}))
    assert got["evidence"].status is Status.WARN and "no junit report for: unit" in got["evidence"].message


def test_pattern_reports_count_as_a_report(repo_factory):
    text = "checks:\n  - {id: unit, run: mvn test, reports: {junit: ['target/surefire-reports/TEST-*.xml']}}\n"
    assert findings(repo_factory({".harness.yaml": text}))["evidence"].status is Status.PASS


def test_an_unstable_baseline_is_reported_by_the_baseline_layer(repo_factory, tmp_path):
    from harness.gate.baseline import BaselineUnstable
    code, out, _ = baseline_doctor(tmp_path, ready(repo_factory), stub(raises=BaselineUnstable("unit: 6 of 10 unstable")))
    assert code == 1 and "unit: 6 of 10 unstable" in out and "unstable_threshold" in out
