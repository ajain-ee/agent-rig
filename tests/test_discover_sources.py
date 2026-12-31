"""Spec: check-discovery, sources and classification. Temporary git repos only; nothing runs."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from conftest import commit_all, write_files
from harness.discover.classify import classify, split_commands
from harness.discover.sources import read_sources


def lock(*names):
    return "version = 1\n" + "".join(f'\n[[package]]\nname = "{n}"\nversion = "1"\n' for n in names)


FULL_LOCK = lock("pytest", "ruff", "black", "mypy", "cogapp", "flake8", "pyright")
JUSTFILE = """# lint things
@lint:
  echo "Linting..."
  uv run black . --check
  uv run mypy llm
  uv run ruff check .
  uv run cog --check -p "import sys, os; sys._called_from_test=True" README.md docs/*.md

test *options:
  uv run pytest {{options}}
"""


def discover(repo):
    from harness import gitutil
    sha = gitutil.head_sha(repo)
    src = read_sources(repo, sha)
    return src, classify(src)


def ids(c):
    return {x.id: x.run for x in c.candidates}


def test_justfile_steps_become_stable_ids_with_uv_run_no_sync(repo_factory):
    repo = repo_factory({"Justfile": JUSTFILE, "uv.lock": FULL_LOCK})
    _, c = discover(repo)
    got = ids(c)
    assert got["format"] == "uv run --no-sync black . --check"
    assert got["types"] == "uv run --no-sync mypy llm"
    assert got["lint"] == "uv run --no-sync ruff check ."
    assert got["docs"].startswith("uv run --no-sync cog --check -p \"import sys, os; sys._called_from_test=True\"")
    assert got["docs"].endswith("README.md docs/*.md")
    assert {x.source for x in c.candidates} == {"Justfile"}
    assert next(x for x in c.candidates if x.id == "lint").where == "recipe lint"
    assert "echo" not in " ".join(n.text for n in c.not_proposed)


def test_pytest_gets_the_junit_report(repo_factory):
    repo = repo_factory({"Justfile": "test:\n  pytest -q tests\n", "uv.lock": FULL_LOCK})
    _, c = discover(repo)
    (unit,) = c.candidates
    assert unit.id == "unit" and unit.junit == "unit.xml" and unit.evidence == "per-test"
    assert unit.run == "uv run --no-sync pytest --junitxml=$HARNESS_OUT/unit.xml -q tests"


def test_makefile_workflow_tox_and_precommit_are_read(repo_factory):
    repo = repo_factory({
        "Makefile": ".PHONY: lint\nlint:\n\t@ruff check .\n\nVAR := 1\n",
        ".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - name: Types\n        run: |\n          mypy src\n"
                                    "      - uses: actions/checkout@v4\n",
        "tox.ini": "[testenv]\ncommands =\n    black --check .\n",
        ".pre-commit-config.yaml": "repos:\n- repo: local\n  hooks:\n  - {id: cog, entry: cog --check README.md}\n"
                                   "- repo: https://x/y\n  hooks:\n  - {id: remote-hook}\n",
        "uv.lock": FULL_LOCK})
    src, c = discover(repo)
    got = ids(c)
    assert set(got) == {"lint", "types", "format", "docs"}
    assert {x.source for x in c.candidates} == {"Makefile", ".github/workflows/ci.yml", "tox.ini", ".pre-commit-config.yaml"}
    assert any("remote hook" in n.reason for n in c.not_proposed)
    assert any(x.where == "job t, Types" for x in c.candidates)


def test_tool_missing_from_the_lock_is_not_proposed_with_the_reason(repo_factory):
    repo = repo_factory({"Justfile": "lint:\n  ruff check .\n", "uv.lock": lock("pytest")})
    _, c = discover(repo)
    assert c.candidates == []
    (n,) = c.not_proposed
    assert "not in uv.lock" in n.reason and "ruff" in n.reason and n.source == "Justfile"


def test_no_lock_means_nothing_is_proposed(repo_factory):
    _, c = discover(repo_factory({"Justfile": "t:\n  pytest\n"}))
    assert c.candidates == [] and "not in uv.lock" in c.not_proposed[0].reason


def test_unknown_tool_is_listed_with_source_and_reason(repo_factory):
    _, c = discover(repo_factory({"Justfile": "x:\n  shellcheck run.sh\n", "uv.lock": FULL_LOCK}))
    (n,) = c.not_proposed
    assert "shellcheck" in n.reason and "table" in n.reason and n.source == "Justfile" and n.where == "recipe x"


def test_ruff_beats_flake8_and_mypy_beats_pyright(repo_factory):
    repo = repo_factory({"Justfile": "a:\n  flake8 .\n  ruff check .\n  pyright\n  mypy .\n", "uv.lock": FULL_LOCK})
    _, c = discover(repo)
    assert ids(c) == {"lint": "uv run --no-sync ruff check .", "types": "uv run --no-sync mypy ."}
    assert sum("takes precedence" in n.reason for n in c.not_proposed) == 2


def test_flake8_alone_is_the_lint_check(repo_factory):
    _, c = discover(repo_factory({"Justfile": "a:\n  flake8 .\n", "uv.lock": FULL_LOCK}))
    assert ids(c) == {"lint": "uv run --no-sync flake8 ."}


def test_same_command_in_two_sources_is_one_check_and_a_different_one_is_listed(repo_factory):
    repo = repo_factory({"Justfile": "l:\n  ruff check .\n",
                         ".github/workflows/ci.yml": "jobs:\n  a:\n    steps:\n      - run: ruff check .\n"
                                                      "      - run: ruff check src\n",
                         "uv.lock": FULL_LOCK})
    _, c = discover(repo)
    assert [x.source for x in c.candidates] == ["Justfile"]
    assert len(c.not_proposed) == 1 and "already taken" in c.not_proposed[0].reason


def test_ruff_format_is_a_format_check(repo_factory):
    _, c = discover(repo_factory({"Justfile": "f:\n  ruff format --check .\n", "uv.lock": FULL_LOCK}))
    assert ids(c) == {"format": "uv run --no-sync ruff format --check ."}


@pytest.mark.parametrize("line,why", [
    ("uv run --with x pytest", "--with"),
    ("pytest | tee out", "pipe"),
    ("ruff check . || true", "pipe"),
    ("echo ${{ matrix.x }} pytest", ""),
    ("pytest 'unclosed", "unclosed"),
])
def test_commands_that_cannot_be_judged_are_listed_not_proposed(repo_factory, line, why):
    repo = repo_factory({"Justfile": f"t:\n  {line}\n", "uv.lock": FULL_LOCK})
    _, c = discover(repo)
    assert "unit" not in ids(c) and "lint" not in ids(c)
    if why:
        assert any(why in n.reason for n in c.not_proposed)


def test_python_dash_m_and_venv_paths_are_looked_through(repo_factory):
    repo = repo_factory({"Justfile": "a:\n  uv run python -m black --check .\n  .venv/bin/mypy src\n", "uv.lock": FULL_LOCK})
    _, c = discover(repo)
    assert ids(c) == {"format": "uv run --no-sync black --check .", "types": "uv run --no-sync mypy src"}


def test_working_tree_edit_is_ignored(repo_factory):
    repo = repo_factory({"Justfile": "l:\n  ruff check .\n", "uv.lock": FULL_LOCK})
    write_files(repo, {"Justfile": "l:\n  black .\n"})
    _, c = discover(repo)
    assert ids(c) == {"lint": "uv run --no-sync ruff check ."}


def test_oversized_source_is_skipped_with_a_note(repo_factory):
    repo = repo_factory({"Justfile": "l:\n  ruff check .\n" + "# x\n" * 300_000, "uv.lock": FULL_LOCK})
    src, c = discover(repo)
    assert c.candidates == [] and any("Justfile not read: larger than" in n for n in src.notes)


def test_at_most_twenty_source_files_are_read(repo_factory):
    files = {f".github/workflows/w{i:02}.yml": "jobs: {}\n" for i in range(25)}
    src, _ = discover(repo_factory({**files, "uv.lock": FULL_LOCK}))
    assert len(src.files) == 20 and sum("limit of 20" in n for n in src.notes) == 5


def test_unreadable_content_is_a_note_not_an_error(repo_factory):
    repo = repo_factory({".github/workflows/bad.yml": "a: [unclosed\n", "tox.ini": "no section header\n",
                         "uv.lock": FULL_LOCK})
    _, c = discover(repo)
    assert len(c.not_proposed) == 2 and all("not valid YAML" in n.reason or "not readable" in n.reason
                                             for n in c.not_proposed)


def test_hostile_names_are_shown_through_printable(repo_factory):
    repo = repo_factory({"Justfile": "ev\x1b[31mil:\n  rm\x1b[2J -rf .\n  ruff\x07 check .\n", "uv.lock": FULL_LOCK})
    src, c = discover(repo)
    for n in c.not_proposed:
        assert "\x1b" not in n.text and "\x1b" not in n.where and "\x07" not in n.text


def test_split_commands_respects_quotes():
    assert split_commands("a && b ; c") == ["a", "b", "c"]
    assert split_commands('x -p "a; b" && y') == ['x -p "a; b"', "y"]
