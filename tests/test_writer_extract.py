"""Spec: writer-session, patch extraction (fake `sbx`; the real-VM check is in the integration test)."""

import pytest

from fakesbx import Behave, FakeSbx
from harness.gate.intake import PatchRejected
from harness.sandbox.sbx import SbxAdapter
from harness.writer.extract import PATCH_DIR, PATCH_NAME, ExtractError, extract_patch
from harness.writer.vm import WriterVM

NAME = "harness-20261226T063000Z-ab12cd34-writer"
SHA = "c" * 40
PATH = f"{PATCH_DIR}/{PATCH_NAME}"


@pytest.fixture
def env():
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    return fake, adapter, WriterVM(adapter.create(NAME, agent="claude"), SHA)


def put_patch(data):
    return lambda vm: vm.files.__setitem__(PATH, ("file", data))


def test_the_script_runs_against_the_baseline_sha_and_the_file_is_read_out(env):
    fake, adapter, vm = env
    fake.then(Behave(effect=put_patch(b"diff --git a/x b/x\n")))
    assert extract_patch(adapter, vm) == b"diff --git a/x b/x\n"
    call = [c for c in fake.calls if c[1] == "exec" and "git add -A" in " ".join(c)][-1]
    assert call[-1] == SHA and "--cached" in " ".join(call) and "HEAD" not in call[-2] and "-w" in call
    assert call[call.index("-w") + 1] == "/work"
    assert "--no-ext-diff" in " ".join(call) and "--no-textconv" in " ".join(call) and "--full-index" in " ".join(call)


def test_an_empty_patch_is_returned_as_empty_bytes(env):
    fake, adapter, vm = env
    fake.then(Behave(effect=put_patch(b"")))
    assert extract_patch(adapter, vm) == b""


def test_a_failed_script_is_an_extraction_error(env):
    fake, adapter, vm = env
    fake.then(Behave(rc=128, err=b"fatal: bad object " + SHA.encode()))
    with pytest.raises(ExtractError, match="bad object"):
        extract_patch(adapter, vm)


def test_a_timed_out_script_is_an_extraction_error(env):
    fake, adapter, vm = env
    fake.then(Behave(hang=True))
    with pytest.raises(ExtractError, match="timed-out"):
        extract_patch(adapter, vm, timeout=10)


@pytest.mark.parametrize("kind", ["absent", "link", "dir"])
def test_a_missing_or_refused_file_is_an_extraction_error(env, kind):
    fake, adapter, vm = env
    effects = {"absent": lambda v: None,
               "link": lambda v: v.files.__setitem__(PATH, ("link", "/etc/passwd")),
               "dir": lambda v: v.files.__setitem__(PATH, ("dir", b""))}
    fake.then(Behave(effect=effects[kind]))
    with pytest.raises(ExtractError):
        extract_patch(adapter, vm)


def test_an_oversized_patch_is_a_size_rejection(env, monkeypatch):
    fake, adapter, vm = env
    monkeypatch.setattr("harness.writer.extract.MAX_PATCH_BYTES", 10)
    fake.then(Behave(effect=put_patch(b"x" * 11)))
    with pytest.raises(PatchRejected) as exc:
        extract_patch(adapter, vm)
    assert exc.value.kind == "size"


def test_a_non_hex_baseline_is_refused_before_anything_runs():
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    vm = WriterVM(adapter.create(NAME, agent="claude"), "HEAD; rm -rf /")
    before = len(fake.calls)
    with pytest.raises(ValueError):
        extract_patch(adapter, vm)
    assert len(fake.calls) == before
