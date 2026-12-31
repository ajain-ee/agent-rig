"""Spec: repo-scan. Facts come from HEAD, bounded, never executed; temporary repositories only."""

import os

import pytest

from conftest import commit_all, git, write_files
from harness import repo_scan
from harness.repo_scan import printable, scan

PYPROJECT = """[project]
name = "x"
version = "0.1"
dependencies = ["attrs>=23"]

[dependency-groups]
dev = ["pytest>=8"]

[tool.pytest.ini_options]
addopts = "-q"
"""
LOCK = """version = 1

[[package]]
name = "attrs"
version = "23.1"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "pytest"
version = "8.0.0"
source = { registry = "https://pypi.org/simple" }
"""


def uv_repo(repo_factory, **extra):
    return repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": LOCK, "tests/test_a.py": "def test_a(): pass\n",
                         "src/x/__init__.py": "", **extra})


# -- the base commit is the source -----------------------------------------------------------------

def test_a_working_tree_only_manifest_is_not_a_fact(repo_factory):
    repo = repo_factory({"README": "x"})
    (repo / "go.mod").write_text("module x\n")
    f = scan(repo)
    assert f.manifests == () and ("??", "go.mod") in f.uncommitted


def test_an_uncommitted_edit_is_noticed_and_the_committed_content_is_described(repo_factory):
    repo = uv_repo(repo_factory)
    write_files(repo, {"pyproject.toml": "[project]\nname = 'changed'\n"})
    f = scan(repo)
    assert ("M", "pyproject.toml") in f.uncommitted
    assert f.pytest_in_lock and "[tool.pytest] in pyproject.toml" in f.pytest_signs      # the committed version


def test_policy_and_notice_are_loaded_from_the_base(repo_factory):
    repo = repo_factory({".harness.yaml": "checks:\n  - {id: unit, run: pytest}\n", "pyproject.toml": PYPROJECT})
    f = scan(repo)
    assert f.policy.kind == "declared" and f.inferred is None and [c.id for c in f.effective_policy.checks] == ["unit"]
    bare = scan(repo_factory({"pyproject.toml": PYPROJECT}))
    assert bare.policy.kind == "absent" and bare.inferred is not None and bare.effective_policy is bare.inferred


def test_an_invalid_policy_is_reported_not_raised(repo_factory):
    f = scan(repo_factory({".harness.yaml": "bogus: 1\n"}))
    assert f.policy.kind == "invalid" and f.policy.errors and f.effective_policy is None


def test_not_a_repository_and_no_commit_are_facts_not_exceptions(tmp_path, repo_factory):
    f = scan(tmp_path / "nowhere")
    assert not f.has_commit and f.error
    empty = repo_factory({"a": "b"}, commit=False)
    g = scan(empty)
    assert not g.has_commit and g.error and g.base_sha is None


# -- detections ------------------------------------------------------------------------------------

def test_a_uv_project_with_pytest(repo_factory):
    f = scan(uv_repo(repo_factory))
    assert f.manifests == ("pyproject.toml",) and f.has_uv_lock and f.pytest_in_lock
    assert "pytest in the pyproject dependencies" in f.pytest_signs and "1 test file" in f.pytest_signs
    assert f.sources == () and f.submodules == () and f.symlinks == () and not f.has_agents_md


def test_pytest_only_as_a_dependency_is_still_a_sign_but_not_locked(repo_factory):
    f = scan(repo_factory({"pyproject.toml": PYPROJECT.replace("[tool.pytest.ini_options]\naddopts = \"-q\"\n", "")}))
    assert f.pytest_signs == ("pytest in the pyproject dependencies",) and not f.pytest_in_lock


def test_no_sign_of_pytest(repo_factory):
    f = scan(repo_factory({"pyproject.toml": "[project]\nname='x'\nversion='1'\n", "uv.lock": "version = 1\n",
                           "src/a.py": "x = 1\n"}))
    assert f.pytest_signs == () and not f.pytest_in_lock and f.has_uv_lock


def test_pytest_name_matching_is_normalised_and_exact(repo_factory):
    lock = LOCK.replace('name = "pytest"', 'name = "pytest-cov"')
    assert not scan(repo_factory({"pyproject.toml": "[project]\nname='x'\n", "uv.lock": lock})).pytest_in_lock


def test_git_and_path_sources_from_pyproject_and_the_lock_with_credentials_removed(repo_factory):
    pyproject = PYPROJECT + '\n[tool.uv.sources]\nprivate = { git = "https://me:s3cret@github.com/o/private" }\nlocal = { path = "../local" }\n'
    lock = LOCK + '\n[[package]]\nname = "dep"\nversion = "1"\nsource = { git = "https://u:tok@host/o/dep?rev=a#b" }\n'
    f = scan(repo_factory({"pyproject.toml": pyproject, "uv.lock": lock}))
    text = " | ".join(f.sources)
    assert "private: git https://github.com/o/private" in text and "local: path ../local" in text
    assert "dep: git https://host/o/dep?rev=a#b" in text and "s3cret" not in text and "tok@" not in text


def test_pep508_direct_git_reference(repo_factory):
    pyproject = '[project]\nname="x"\nversion="1"\ndependencies = ["thing @ git+https://github.com/o/thing@main"]\n'
    assert scan(repo_factory({"pyproject.toml": pyproject})).sources == ("thing: git https://github.com/o/thing@main",)


def test_submodules_and_symlinks_are_listed(repo_factory):
    sub = repo_factory({"s": "1"})
    repo = repo_factory({"real": "x", "pyproject.toml": PYPROJECT})
    os.symlink("real", repo / "link")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "vendor/sub")
    commit_all(repo)
    f = scan(repo)
    assert f.symlinks == ("link",) and f.submodules == ("vendor/sub",)


def test_agents_md_and_docker_signs(repo_factory):
    repo = repo_factory({"AGENTS.md": "# a\n", "docker-compose.yml": "x: 1\n", "svc/Dockerfile": "FROM x\n",
                         "pyproject.toml": '[project]\nname="x"\nversion="1"\ndependencies=["testcontainers>=4"]\n'})
    f = scan(repo)
    assert f.has_agents_md and set(f.docker_signs) == {"docker-compose.yml", "Dockerfile", "testcontainers dependency"}


def test_an_agents_md_symlink_does_not_count(repo_factory):
    repo = repo_factory({"real.md": "x"})
    os.symlink("real.md", repo / "AGENTS.md")
    commit_all(repo)
    assert not scan(repo).has_agents_md


def test_top_level_directories_are_counted_without_hidden_or_dependency_dirs(repo_factory):
    repo = repo_factory({"src/a.py": "", "src/b.py": "", "tests/t.py": "", ".github/w.yml": "", "node_modules/x/y.js": "",
                         "vendor/v.py": "", "root.txt": ""})
    assert scan(repo).top_dirs == (("src", 2), ("tests", 1))


def test_a_declared_policy_root_moves_the_manifest_search(repo_factory):
    repo = repo_factory({".harness.yaml": "checks:\n  - {id: a, run: x}\nroot: app\n",
                         "app/pyproject.toml": PYPROJECT, "app/uv.lock": LOCK})
    f = scan(repo)
    assert f.base_dir == "app" and f.manifests == ("pyproject.toml",) and f.has_uv_lock and f.pytest_in_lock


def test_a_symlinked_lockfile_is_not_a_lockfile(repo_factory):
    repo = repo_factory({"pyproject.toml": PYPROJECT, "real.lock": LOCK})
    os.symlink("real.lock", repo / "uv.lock")
    commit_all(repo)
    assert not scan(repo).has_uv_lock


# -- bounds ----------------------------------------------------------------------------------------

def test_a_lockfile_over_the_size_limit_is_not_read_but_still_present(repo_factory):
    big = LOCK + "# " + "x" * (repo_scan.MAX_FILE_BYTES + 10) + "\n"
    f = scan(repo_factory({"pyproject.toml": PYPROJECT, "uv.lock": big}))
    assert f.has_uv_lock and not f.pytest_in_lock and any("uv.lock not read: larger than" in n for n in f.notes)


def test_a_huge_tree_is_marked_truncated(repo_factory, monkeypatch):
    monkeypatch.setattr(repo_scan, "MAX_TREE_ENTRIES", 5)
    f = scan(repo_factory({f"f{i}.txt": "x" for i in range(20)}))
    assert f.tree_truncated and any("stopped after 5 entries" in n for n in f.notes)


def test_at_most_fifty_files_are_read(repo_factory, monkeypatch):
    monkeypatch.setattr(repo_scan, "MAX_READS", 1)
    f = scan(uv_repo(repo_factory))
    assert any("limit of 1 files was reached" in n for n in f.notes) and f.has_uv_lock


def test_a_broken_toml_is_a_note_not_a_crash(repo_factory):
    f = scan(repo_factory({"pyproject.toml": "[project\nbroken", "uv.lock": "= nope"}))
    assert any("pyproject.toml could not be parsed" in n for n in f.notes)
    assert any("uv.lock could not be parsed" in n for n in f.notes)


def test_long_lists_are_capped_and_counted(repo_factory):
    repo = repo_factory({f"real{i}": "x" for i in range(1)})
    for i in range(30):
        os.symlink("real0", repo / f"link{i:02}")
    commit_all(repo)
    f = scan(repo)
    assert len(f.symlinks) == repo_scan.MAX_LISTED and f.extra_counts["symlinks"] == 30


# -- untrusted text --------------------------------------------------------------------------------

def test_printable_replaces_control_characters_and_undecodable_bytes():
    assert printable("a\x1b[31mb\nc\x00d") == "a?[31mb?c?d"
    assert printable(b"x\xff".decode("utf-8", "surrogateescape")) == "x?"
    assert printable("y" * 500, 10) == "y" * 10 + "..."


def test_hostile_directory_names_come_back_quoted_and_nothing_runs(repo_factory):
    repo = repo_factory({"evil\x1b[2J/a.py": "x", "tick`dir/b.py": "x", "$(touch pwned)/c.py": "x"})
    f = scan(repo)
    assert all("\x1b" not in d and "\n" not in d for d, _ in f.top_dirs)
    assert ("evil?[2J", 1) in f.top_dirs and not (repo / "pwned").exists()
