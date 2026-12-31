"""Spec: harness-init. Proposals are parsed back through the real policy loader; temporary repositories only."""

import io
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from conftest import commit_all, git, write_files
from test_repo_scan import LOCK, PYPROJECT
from harness import init_cmd, policy as policy_mod
from harness.doctor import repo_layer
from harness.init_cmd import InitError, init_command, propose, validate
from harness.repo_scan import scan
from harness.sandbox.setup import Status


def uv(repo_factory, **extra):
    return repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": LOCK, "src/x/__init__.py": "",
                         "src/x/a.py": "", "tests/test_a.py": "def test_a(): pass\n", **extra})


def run_init(repo, **kw):
    out = io.StringIO()
    code = init_command(out, cwd=repo, **kw)
    return code, out.getvalue()


def proposal(repo):
    facts = scan(repo)
    return propose(facts, facts.root), facts


# -- the proposed policy -------------------------------------------------------------------------------------------

def test_a_supported_repo_gets_exactly_the_promised_policy(repo_factory):
    p, facts = proposal(uv(repo_factory))
    data = policy_mod.parse_yaml(p.policy_text.encode())
    assert data == {"checks": [{"id": "unit", "run": "uv run --no-sync pytest -q --junitxml=$HARNESS_OUT/unit.xml",
                                "reports": {"junit": "unit.xml"}}],
                    "install": "uv sync --frozen", "network": {"registries": ["pypi.org", "files.pythonhosted.org"]}}
    for key in ("protected", "generated", "paths", "sensors", "may_change", "sandbox"):
        assert key not in data
    assert "uv.lock" in p.policy_text and facts.base_sha[:12] in p.policy_text


def test_the_proposal_passes_the_real_validator(repo_factory):
    p, _ = proposal(uv(repo_factory))
    validate(p.policy_text)
    policy, errors = policy_mod.validate_policy(policy_mod.parse_yaml(p.policy_text.encode()), "x" * 64, ())
    assert errors == () and policy.checks[0].spec.junit == "unit.xml"


def test_a_proposal_that_does_not_validate_is_an_internal_error_and_prints_nothing(repo_factory, monkeypatch):
    monkeypatch.setattr(init_cmd, "policy_text", lambda facts: "checks: nope\nbogus: 1\n")
    repo = uv(repo_factory)
    code, out = run_init(repo, write=True)
    assert code == 2 and "internal error" in out and "does not validate" in out
    assert "\nproposed .harness.yaml\n" not in out and "wrote" not in out and "proposed AGENTS.md" not in out
    assert not (repo / ".harness.yaml").exists() and not (repo / "AGENTS.md").exists()


def test_validate_rejects_a_policy_that_lacks_the_promised_keys():
    with pytest.raises(InitError, match="promises"):
        validate("checks:\n  - {id: other, run: x}\n")
    with pytest.raises(InitError, match="not valid YAML"):
        validate("a: [unclosed\n")


def test_git_sources_are_comments_never_hosts(repo_factory):
    lock = LOCK + '\n[[package]]\nname = "dep"\nversion = "1"\nsource = { git = "https://u:tok@github.com/o/dep" }\n'
    p, _ = proposal(repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": lock}))
    assert "#   dep: git https://github.com/o/dep" in p.policy_text and "tok" not in p.policy_text
    data = policy_mod.parse_yaml(p.policy_text.encode())
    assert data["network"]["registries"] == ["pypi.org", "files.pythonhosted.org"]


# -- refusals ------------------------------------------------------------------------------------------------------

def test_no_lockfile_proposes_nothing_and_says_to_run_uv_lock(repo_factory):
    code, out = run_init(repo_factory({"pyproject.toml": PYPROJECT}))
    assert code == 1 and "uv lock" in out and "proposed .harness.yaml" not in out


def test_pytest_not_in_the_lock_proposes_nothing(repo_factory):
    lock = LOCK.replace('name = "pytest"', 'name = "other"')
    code, out = run_init(repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": lock}))
    assert code == 1 and "pytest is not in uv.lock" in out and "dependency group" in out


def test_only_the_lock_proves_pytest(repo_factory):
    bare = "[project]\nname = 'x'\nversion = '1'\n"
    p, _ = proposal(repo_factory({"pyproject.toml": bare, "uv.lock": LOCK}))
    assert p.policy_text is not None and p.refusals == []


def test_a_node_repo_is_unsupported_because_the_image_has_no_node(repo_factory):
    code, out = run_init(repo_factory({"package.json": '{"scripts": {"test": "jest"}}'}))
    assert code == 1 and "package.json" in out and "cannot run that stack" in out


def test_nothing_to_propose_from(repo_factory):
    code, out = run_init(repo_factory({"README": "x"}))
    assert code == 1 and "nothing to propose from" in out


def test_an_existing_committed_policy_is_never_replaced(repo_factory):
    repo = uv(repo_factory, **{".harness.yaml": "checks:\n  - {id: a, run: make test}\n"})
    code, out = run_init(repo, write=True)
    assert code == 1 and "already exists" in out and "harness doctor" in out
    assert git(repo, "show", "HEAD:.harness.yaml").startswith("checks:") and (repo / ".harness.yaml").read_text().startswith("checks:")


def test_an_uncommitted_policy_in_the_working_tree_is_also_in_the_way(repo_factory):
    repo = uv(repo_factory)
    (repo / ".harness.yaml").write_text("mine: 1\n")
    code, out = run_init(repo, write=True)
    assert code == 1 and "not committed" in out and (repo / ".harness.yaml").read_text() == "mine: 1\n"


def test_no_repository_is_a_refusal_not_a_crash(tmp_path):
    code, out = run_init(tmp_path / "nowhere")
    assert code == 1 and "no usable repository" in out


# -- AGENTS.md -----------------------------------------------------------------------------------------------------

def test_agents_md_lists_commands_and_layout_and_nothing_invented(repo_factory):
    p, _ = proposal(uv(repo_factory))
    text = p.agents_text
    assert "- `uv run --no-sync pytest -q --junitxml=$HARNESS_OUT/unit.xml`" in text
    assert "- `src/` (2 files)" in text and "- `tests/` (1 file)" in text
    assert text.count("TODO") == 3 and "# Project" in text and "## Conventions" in text


def test_hidden_and_dependency_directories_are_left_out_of_the_layout(repo_factory):
    p, _ = proposal(uv(repo_factory, **{".github/w.yml": "", "node_modules/a/b.js": "", "vendor/v.py": ""}))
    assert ".github" not in p.agents_text and "node_modules" not in p.agents_text and "vendor" not in p.agents_text


def test_hostile_directory_names_cannot_break_out_of_the_code_span(repo_factory):
    p, _ = proposal(uv(repo_factory, **{"a`b\x1b[2J/x.py": ""}))
    line = next(l for l in p.agents_text.splitlines() if "a" in l and "b" in l and "x.py" not in l and "/" in l and l.startswith("- ``"))
    assert "\x1b" not in p.agents_text and line.startswith("- ``") and line.count("``") == 2


def test_an_existing_agents_md_is_kept_and_the_policy_is_still_proposed(repo_factory):
    repo = uv(repo_factory, **{"AGENTS.md": "# mine\n"})
    p, _ = proposal(repo)
    assert p.agents_text is None and p.policy_text is not None and any("AGENTS.md already exists" in k for k in p.kept)
    code, out = run_init(repo, write=True)
    assert code == 0 and "wrote .harness.yaml" in out and (repo / "AGENTS.md").read_text() == "# mine\n"


def test_agents_md_is_proposed_even_when_only_the_policy_is_in_the_way(repo_factory):
    repo = uv(repo_factory, **{".harness.yaml": "checks:\n  - {id: a, run: make test}\n"})
    p, _ = proposal(repo)
    assert p.policy_text is None and "- `make test`" in p.agents_text


# -- printing and writing ------------------------------------------------------------------------------------------

def test_the_default_prints_and_writes_nothing(repo_factory):
    repo = uv(repo_factory)
    before = (git(repo, "status", "--porcelain"), sorted(p.name for p in repo.iterdir()))
    code, out = run_init(repo)
    assert code == 0 and "proposed .harness.yaml" in out and "proposed AGENTS.md" in out and "init --write" in out
    assert (git(repo, "status", "--porcelain"), sorted(p.name for p in repo.iterdir())) == before


def test_write_creates_the_files_and_prints_the_git_commands_without_running_them(repo_factory):
    repo = uv(repo_factory)
    head = git(repo, "rev-parse", "HEAD")
    code, out = run_init(repo, write=True)
    assert code == 0 and "wrote .harness.yaml" in out and "wrote AGENTS.md" in out
    assert "git add .harness.yaml AGENTS.md" in out and 'git commit -m "Add harness policy and AGENTS.md"' in out
    assert "init --write" not in out
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "diff", "--cached") == ""
    assert sorted(l[3:] for l in git(repo, "status", "--porcelain").splitlines()) == [".harness.yaml", "AGENTS.md"]
    assert (os.stat(repo / ".harness.yaml").st_mode & 0o777) in (0o644, 0o640, 0o600)    # umask may narrow it, never widen


def test_a_written_file_is_not_world_writable_or_executable(repo_factory):
    repo = uv(repo_factory)
    run_init(repo, write=True)
    assert os.stat(repo / ".harness.yaml").st_mode & 0o133 == 0


def test_a_dangling_symlink_in_the_way_is_not_written_through(repo_factory, tmp_path):
    repo = uv(repo_factory)
    victim = tmp_path / "victim.md"
    os.symlink(victim, repo / "AGENTS.md")
    code, out = run_init(repo, write=True)
    assert not victim.exists() and (repo / "AGENTS.md").is_symlink()
    assert "AGENTS.md already exists" in out and (repo / ".harness.yaml").exists() and code == 0


def test_a_symlinked_policy_file_is_in_the_way_too(repo_factory, tmp_path):
    repo = uv(repo_factory)
    os.symlink(tmp_path / "elsewhere", repo / ".harness.yaml")
    code, out = run_init(repo, write=True)
    assert code == 1 and not (tmp_path / "elsewhere").exists()


def test_a_second_write_changes_nothing(repo_factory):
    repo = uv(repo_factory)
    run_init(repo, write=True)
    before = {n: (repo / n).read_text() for n in (".harness.yaml", "AGENTS.md")}
    code, out = run_init(repo, write=True)
    assert code == 1 and {n: (repo / n).read_text() for n in before} == before


def test_the_commit_reminder_and_uncommitted_note(repo_factory):
    repo = uv(repo_factory)
    write_files(repo, {"pyproject.toml": PYPROJECT + "\n# edited\n"})
    code, out = run_init(repo)
    assert "reads policy and AGENTS.md from the commit" in out and "init read the committed versions" in out and "pyproject.toml" in out


def test_init_never_runs_a_git_command_that_changes_the_repository(repo_factory, monkeypatch):
    import subprocess
    calls = []
    real = subprocess.run
    popen = subprocess.Popen

    def spy_run(cmd, *a, **k):
        calls.append(cmd)
        return real(cmd, *a, **k)

    def spy_popen(cmd, *a, **k):
        calls.append(cmd)
        return popen(cmd, *a, **k)
    repo = uv(repo_factory)
    monkeypatch.setattr(subprocess, "run", spy_run)
    monkeypatch.setattr(subprocess, "Popen", spy_popen)
    run_init(repo, write=True)
    verbs = {c[c.index("-C") + 2] for c in calls if c and c[0] == "git" and "-C" in c}
    assert verbs and verbs <= {"rev-parse", "ls-tree", "cat-file", "show", "status"}, verbs


# -- the round trip ------------------------------------------------------------------------------------------------

def test_scan_propose_commit_then_doctor_sees_a_declared_policy_with_clean_evidence(repo_factory):
    repo = uv(repo_factory)
    assert {n: r.status for n, r in {l.name: l.result for l in repo_layer(scan(repo))}.items()}["checks"] is Status.WARN
    run_init(repo, write=True)
    commit_all(repo)
    got = {l.name: l.result for l in repo_layer(scan(repo))}
    assert got["policy"].status is Status.PASS and "declared policy" in got["policy"].message
    assert got["checks"].status is Status.PASS and got["evidence"].status is Status.PASS
    assert got["briefing"].status is Status.PASS and got["install"].status is Status.PASS
    load = policy_mod.load_policy(repo, git(repo, "rev-parse", "HEAD"))
    assert load.kind == "declared" and load.policy.checks[0].spec.junit == "unit.xml"


def test_the_cli_has_an_init_command(repo_factory):
    from harness.cli import build_parser
    assert build_parser().parse_args(["init", "--write"]).write is True and build_parser().parse_args(["init"]).write is False
