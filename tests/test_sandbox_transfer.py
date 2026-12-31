"""Spec: sandbox-file-transfer (named files only, verified on the host)."""

import os
import stat

import pytest

from fakesbx import FakeSbx
from harness.sandbox import CopyError, SandboxError, UnsafeFileError
from harness.sandbox import transfer
from harness.sandbox.sbx import SbxAdapter

NAME = "harness-20261226T063000Z-ab12cd34-verifier-1"
OUT = "/tmp/out"
CAP = 1000


@pytest.fixture
def world(tmp_path):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create(NAME)
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    return fake, adapter, handle, scratch


def get(adapter, handle, scratch, name="report.xml", cap=CAP):
    return adapter.copy_out_file(handle, OUT, name, scratch=scratch, max_bytes=cap)


def test_declared_report_is_returned_and_nothing_is_left_behind(world):
    fake, adapter, handle, scratch = world
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("file", b"<xml/>")
    r = get(adapter, handle, scratch)
    assert r.data == b"<xml/>" and r.reason == ""
    assert list(scratch.iterdir()) == []


def test_missing_file_is_none_not_an_error(world):
    fake, adapter, handle, scratch = world
    r = get(adapter, handle, scratch)
    assert r.data is None and r.reason == "absent"


def test_only_single_files_are_copied_never_directories(world):
    fake, adapter, handle, scratch = world
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("file", b"x")
    get(adapter, handle, scratch)
    cps = fake.commands("cp")
    assert len(cps) == 1 and cps[0][2] == f"{NAME}:{OUT}/report.xml"


@pytest.mark.parametrize("bad", ["a/b.xml", "../x", "..", ".", "", "a\\b", "x\x00y", " x"])
def test_unsafe_names_refused_before_any_call(world, bad):
    fake, adapter, handle, scratch = world
    calls = len(fake.calls)
    with pytest.raises(UnsafeFileError):
        get(adapter, handle, scratch, name=bad)
    assert len(fake.calls) == calls


@pytest.mark.parametrize("bad", ["relative/dir", "/tmp/../etc", "", "/x\x00"])
def test_unsafe_vm_dirs_refused(world, bad):
    fake, adapter, handle, scratch = world
    with pytest.raises(UnsafeFileError):
        adapter.copy_out_file(handle, bad, "r.xml", scratch=scratch, max_bytes=CAP)


# -- hostile VM -----------------------------------------------------------------------

def test_symlink_in_the_vm_is_refused_by_the_precheck(world, tmp_path):
    fake, adapter, handle, scratch = world
    secret = tmp_path / "host-secret.txt"
    secret.write_text("HOST-SECRET")
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("link", str(secret))
    r = get(adapter, handle, scratch)
    assert r.data is None and "symlink" in r.reason
    assert not fake.commands("cp")


def test_symlink_that_lands_on_the_host_is_refused_even_if_the_vm_lies(world, tmp_path):
    """The VM answers 'regular file' but sbx cp recreates a symlink on the host."""
    fake, adapter, handle, scratch = world
    secret = tmp_path / "host-secret.txt"
    secret.write_text("HOST-SECRET")
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("link", str(secret))
    fake.lie_precheck = "file 11"
    r = get(adapter, handle, scratch)
    assert r.data is None and "symlink refused" in r.reason
    assert b"HOST-SECRET" not in repr(r).encode()
    assert list(scratch.iterdir()) == []
    assert secret.read_text() == "HOST-SECRET"


def test_oversized_file_is_not_copied_when_the_vm_is_honest(world):
    fake, adapter, handle, scratch = world
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("file", b"x" * (CAP + 1))
    r = get(adapter, handle, scratch)
    assert r.data is None and "cap" in r.reason
    assert not fake.commands("cp")


def test_oversized_file_is_deleted_when_the_vm_lies_about_size(world):
    fake, adapter, handle, scratch = world
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("file", b"x" * (CAP + 1))
    fake.lie_precheck = "file 10"
    r = get(adapter, handle, scratch)
    assert r.data is None and "cap" in r.reason
    assert list(scratch.iterdir()) == []


def test_directory_in_place_of_a_file(world):
    fake, adapter, handle, scratch = world
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("dir", b"")
    r = get(adapter, handle, scratch)
    assert r.data is None and "not a regular file" in r.reason


def test_directory_that_lands_on_the_host_when_the_vm_lies(world):
    fake, adapter, handle, scratch = world
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("dir", b"")
    fake.lie_precheck = "file 1"
    r = get(adapter, handle, scratch)
    assert r.data is None and "not a regular file" in r.reason
    assert list(scratch.iterdir()) == []


def test_unexpected_precheck_answer_is_an_error_not_a_guess(world):
    fake, adapter, handle, scratch = world
    fake.lie_precheck = "banana"
    with pytest.raises(CopyError, match="unexpected"):
        get(adapter, handle, scratch)


# -- failures are surfaced ------------------------------------------------------------

def test_failed_copy_raises_a_typed_error_with_the_exit_code(world):
    fake, adapter, handle, scratch = world
    fake.vms[NAME].files[f"{OUT}/report.xml"] = ("file", b"x")
    fake.cp_rc = 7
    with pytest.raises(CopyError) as info:
        get(adapter, handle, scratch)
    assert info.value.returncode == 7
    assert list(scratch.iterdir()) == []


def test_copy_from_a_missing_sandbox_raises(world):
    fake, adapter, handle, scratch = world
    del fake.vms[NAME]
    with pytest.raises(SandboxError):
        get(adapter, handle, scratch)


# -- copy in --------------------------------------------------------------------------

def test_copy_in_calls_sbx_cp(world, tmp_path):
    fake, adapter, handle, _ = world
    src = tmp_path / "patch.diff"
    src.write_text("diff")
    adapter.copy_in(handle, src, "/work/patch.diff")
    assert fake.commands("cp")[0][2:] == [str(src), f"{NAME}:/work/patch.diff"]


def test_copy_in_refuses_bad_paths_and_failures(world, tmp_path):
    fake, adapter, handle, _ = world
    with pytest.raises(CopyError, match="absolute"):
        adapter.copy_in(handle, tmp_path.relative_to(tmp_path), "/x")
    with pytest.raises(CopyError, match="does not exist"):
        adapter.copy_in(handle, tmp_path / "nope", "/x")
    f = tmp_path / "f"; f.write_text("1")
    with pytest.raises(CopyError, match="VM path"):
        adapter.copy_in(handle, f, "relative")
    fake.cp_rc = 1
    with pytest.raises(CopyError):
        adapter.copy_in(handle, f, "/x")


# -- the host-side verifier on its own ------------------------------------------------

def test_read_verified_accepts_a_regular_file(tmp_path):
    (tmp_path / "a").write_bytes(b"hello")
    assert transfer.read_verified(tmp_path, "a", 10) == b"hello"


def test_read_verified_refuses_symlink_dir_missing_and_big(tmp_path):
    target = tmp_path / "t"; target.write_bytes(b"s")
    os.symlink(target, tmp_path / "link")
    (tmp_path / "d").mkdir()
    (tmp_path / "big").write_bytes(b"x" * 50)
    for name in ("link", "d", "missing"):
        with pytest.raises(UnsafeFileError):
            transfer.read_verified(tmp_path, name, 100)
    with pytest.raises(UnsafeFileError, match="cap"):
        transfer.read_verified(tmp_path, "big", 10)


def test_private_dirs_are_fresh_empty_and_0700(tmp_path):
    a, b = transfer.make_private_dir(tmp_path), transfer.make_private_dir(tmp_path)
    assert a != b and list(a.iterdir()) == []
    assert stat.S_IMODE(os.stat(a).st_mode) == 0o700


def test_remove_tree_does_not_follow_links(tmp_path):
    victim = tmp_path / "victim"; victim.mkdir(); (victim / "keep").write_text("k")
    d = tmp_path / "d"; d.mkdir(); os.symlink(victim, d / "link")
    transfer.remove_tree(d)
    assert not d.exists() and (victim / "keep").read_text() == "k"
