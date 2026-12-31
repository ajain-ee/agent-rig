import os

import pytest

from harness import safefs
from harness.safefs import UnsafePathError


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "root"
    r.mkdir()
    return r


def test_normal_write_and_append(root):
    safefs.make_dir(root, "runs/a")
    p = safefs.write_new(root, "runs/a/report.md", "hello")
    assert p.read_text() == "hello"
    safefs.append_text(root, "runs/a/run.jsonl", "one\n")
    safefs.append_text(root, "runs/a/run.jsonl", "two\n")
    assert (root / "runs/a/run.jsonl").read_text() == "one\ntwo\n"


def test_permissions_are_private(root):
    safefs.make_dir(root, "runs/a")
    safefs.write_new(root, "runs/a/x", "x")
    assert (root / "runs/a").stat().st_mode & 0o077 == 0
    assert (root / "runs/a/x").stat().st_mode & 0o077 == 0


def test_symlinked_target_refused(root, tmp_path):
    safefs.make_dir(root, "runs/a")
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    os.symlink(victim, root / "runs/a/report.md")
    with pytest.raises(UnsafePathError):
        safefs.write_new(root, "runs/a/report.md", "pwn")
    with pytest.raises(UnsafePathError):
        safefs.append_text(root, "runs/a/report.md", "pwn")
    assert victim.read_text() == "keep"


def test_dangling_symlink_target_refused(root, tmp_path):
    safefs.make_dir(root, "runs/a")
    os.symlink(tmp_path / "nowhere", root / "runs/a/report.md")
    with pytest.raises(UnsafePathError):
        safefs.write_new(root, "runs/a/report.md", "pwn")


def test_symlinked_parent_folder_refused(root, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (root / "runs").mkdir()
    os.symlink(other, root / "runs/a")
    with pytest.raises(UnsafePathError):
        safefs.make_dir(root, "runs/a")
    with pytest.raises(UnsafePathError):
        safefs.write_new(root, "runs/a/report.md", "pwn")
    assert list(other.iterdir()) == []


def test_symlinked_intermediate_dir_refused(root, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    os.symlink(other, root / "runs")
    with pytest.raises(UnsafePathError):
        safefs.make_dir(root, "runs/a")


@pytest.mark.parametrize("rel", ["../escape", "runs/../../escape", "/abs/path", ""])
def test_escape_and_malformed_refused(root, rel):
    with pytest.raises(UnsafePathError):
        safefs.write_new(root, rel, "x")


def test_exclusive_dir_and_file(root):
    safefs.make_dir(root, "runs/a")
    with pytest.raises(FileExistsError):
        safefs.make_dir(root, "runs/a")
    safefs.write_new(root, "runs/a/f", "1")
    with pytest.raises(FileExistsError):
        safefs.write_new(root, "runs/a/f", "2")
    assert (root / "runs/a/f").read_text() == "1"
