"""gitutil helpers added for the repo scan: a bounded recursive tree listing and a read-only status check."""

import os

import pytest

from conftest import commit_all, git, write_files
from harness import gitutil


def head(repo):
    return git(repo, "rev-parse", "HEAD")


def test_list_tree_returns_every_file_with_mode_and_type(repo_factory):
    repo = repo_factory({"a.py": "x", "src/b.py": "y", "src/deep/c.txt": "z"})
    items, truncated = gitutil.list_tree(repo, head(repo))
    assert not truncated and sorted(i.path for i in items) == ["a.py", "src/b.py", "src/deep/c.txt"]
    assert {i.mode for i in items} == {"100644"} and {i.type for i in items} == {"blob"}


def test_list_tree_marks_symlinks_and_submodules(repo_factory, tmp_path):
    sub = repo_factory({"s": "1"})
    repo = repo_factory({"real": "x"})
    os.symlink("real", repo / "link")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "vendor/sub")
    commit_all(repo)
    by = {i.path: i for i in gitutil.list_tree(repo, head(repo))[0]}
    assert by["link"].is_symlink and by["vendor/sub"].is_submodule and not by["real"].is_symlink


def test_list_tree_stops_at_the_limit_and_says_so(repo_factory):
    repo = repo_factory({f"f{i:03}.txt": "x" for i in range(50)})
    items, truncated = gitutil.list_tree(repo, head(repo), limit=10)
    assert truncated and len(items) == 10
    items, truncated = gitutil.list_tree(repo, head(repo), limit=50)
    assert len(items) == 50 and not truncated                 # exactly the limit is not "more than"
    items, truncated = gitutil.list_tree(repo, head(repo), limit=49)
    assert len(items) == 49 and truncated


def test_list_tree_keeps_odd_names_intact(repo_factory):
    names = ["with space.txt", "tab\there.txt", "new\nline.txt", "back`tick.txt", "uni\u00e9.txt"]
    repo = repo_factory({n: "x" for n in names})
    assert sorted(i.path for i in gitutil.list_tree(repo, head(repo))[0]) == sorted(names)


def test_list_tree_on_a_bad_commit_raises(repo_factory):
    repo = repo_factory({"a": "x"})
    with pytest.raises(gitutil.GitError):
        gitutil.list_tree(repo, "0" * 40)


def test_status_paths_reports_edits_and_untracked_files_and_nothing_else(repo_factory):
    repo = repo_factory({"pyproject.toml": "a", "AGENTS.md": "a", "other.txt": "a"})
    assert gitutil.status_paths(repo, ["pyproject.toml", "AGENTS.md", ".harness.yaml"]) == []
    write_files(repo, {"pyproject.toml": "b", ".harness.yaml": "x: 1\n", "other.txt": "b"})
    got = dict((p, s) for s, p in gitutil.status_paths(repo, ["pyproject.toml", "AGENTS.md", ".harness.yaml"]))
    assert got == {"pyproject.toml": "M", ".harness.yaml": "??"}          # other.txt was not asked about


def test_status_paths_does_not_change_the_repository(repo_factory):
    repo = repo_factory({"pyproject.toml": "a"})
    write_files(repo, {"pyproject.toml": "b"})
    before = (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD"))
    gitutil.status_paths(repo, ["pyproject.toml"])
    assert (git(repo, "status", "--porcelain"), git(repo, "rev-parse", "HEAD")) == before


def test_status_paths_takes_names_literally(repo_factory):
    repo = repo_factory({"a*.txt": "1", "ab.txt": "1"})
    write_files(repo, {"ab.txt": "2"})
    assert gitutil.status_paths(repo, ["a*.txt"]) == []
