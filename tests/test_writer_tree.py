"""Spec: writer-session, the writer VM starts from the base commit. Real git, host only."""

import os
import subprocess
from pathlib import Path

import pytest

from conftest import _ENV, git, write_files
from harness.writer.tree import EXCLUDES, writer_tree

FILES = {"src/app.py": "print('hi')\n", "tests/test_app.py": "def test_x():\n    assert True\n",
         "bin/tool.sh": "#!/bin/sh\n", ".gitignore": "*.log\n"}


@pytest.fixture
def base(repo_factory):
    repo = repo_factory(FILES)
    os.chmod(repo / "bin/tool.sh", 0o755)
    git(repo, "update-index", "--chmod=+x", "bin/tool.sh")
    git(repo, "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "exec")
    return repo, git(repo, "rev-parse", "HEAD")


def local(tree: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(tree), *args], capture_output=True, check=True, env=_ENV).stdout.decode().strip()


def test_uncommitted_host_edits_do_not_reach_the_writer(base):
    repo, sha = base
    (repo / "src/app.py").write_text("print('DIRTY')\n")
    write_files(repo, {"untracked.txt": "x"})
    with writer_tree(repo, sha) as wt:
        assert (wt.path / "src/app.py").read_text() == "print('hi')\n"
        assert not (wt.path / "untracked.txt").exists()


def test_exactly_one_commit_and_no_remote(base):
    repo, sha = base
    with writer_tree(repo, sha) as wt:
        assert local(wt.path, "rev-list", "--count", "HEAD") == "1"
        assert local(wt.path, "remote") == ""
        assert local(wt.path, "rev-parse", "HEAD") == wt.baseline_sha
        assert local(wt.path, "status", "--porcelain") == ""           # the tree equals the commit


def test_exec_bit_is_kept_and_a_clean_diff_is_empty(base):
    repo, sha = base
    with writer_tree(repo, sha) as wt:
        assert os.stat(wt.path / "bin/tool.sh").st_mode & 0o100
        local(wt.path, "add", "-A")
        assert local(wt.path, "diff", "--cached", "--binary", wt.baseline_sha) == ""


def test_exclude_entries_keep_install_output_out_of_the_diff(base):
    repo, sha = base
    with writer_tree(repo, sha) as wt:
        write_files(wt.path, {".venv/lib/x.py": "x", "node_modules/m/i.js": "x", "src/__pycache__/a.pyc": "x",
                              "src/new.py": "y = 1\n"})
        local(wt.path, "add", "-A")
        names = local(wt.path, "diff", "--cached", "--name-only", wt.baseline_sha).splitlines()
        assert names == ["src/new.py"]
    assert ".venv/" in EXCLUDES and "node_modules/" in EXCLUDES and "__pycache__/" in EXCLUDES


def test_the_baseline_sha_is_deterministic_for_the_same_base(base):
    repo, sha = base
    with writer_tree(repo, sha) as a, writer_tree(repo, sha) as b:
        assert a.baseline_sha == b.baseline_sha


def test_no_sample_hooks_and_nothing_is_left_behind(base):
    repo, sha = base
    with writer_tree(repo, sha) as wt:
        hooks = wt.path / ".git" / "hooks"
        assert not hooks.exists() or not any(hooks.iterdir())
        scratch = wt.path.parent
    assert not scratch.exists()


def test_no_symlinks_are_created_for_a_plain_tree(base):
    repo, sha = base
    with writer_tree(repo, sha) as wt:
        assert not any(p.is_symlink() for p in wt.path.rglob("*"))


def test_a_patch_from_the_local_baseline_equals_one_against_the_base_sha(base, tmp_path):
    """Spike D: the bytes are identical, so S5's intake applies them to the real base."""
    from harness.gate.intake import extract_command, prepare_candidate
    repo, sha = base
    with writer_tree(repo, sha) as wt:
        write_files(wt.path, {"src/app.py": "print('changed')\n", "src/new.py": "n = 1\n"})
        local_patch = subprocess.run(extract_command(wt.baseline_sha), cwd=wt.path, capture_output=True,
                                     check=True, env=_ENV).stdout
    work = tmp_path / "w"
    subprocess.run(["git", "clone", "-q", str(repo), str(work)], check=True, env=_ENV)
    write_files(work, {"src/app.py": "print('changed')\n", "src/new.py": "n = 1\n"})
    host_patch = subprocess.run(extract_command(sha), cwd=work, capture_output=True, check=True, env=_ENV).stdout
    assert local_patch == host_patch and local_patch
    with prepare_candidate(repo, sha, local_patch, scanner=None) as cand:
        assert {c.path for c in cand.result.changes} == {"src/app.py", "src/new.py"}
