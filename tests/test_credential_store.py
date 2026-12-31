"""Spec: credential-command (safe storage, status, keychain helpers)."""

import os
import stat

import pytest

from harness import safefs
from harness.injector import store
from harness.injector.credential import KEYCHAIN_SERVICE, FILE_RELATIVE, Token
from harness.sandbox.base import ProcResult, SandboxError

GOOD = "sk-ant-oat01-" + "A" * 40
OTHER = "sk-ant-oat01-" + "B" * 40


@pytest.fixture
def env(tmp_path):
    return {"HARNESS_HOME": str(tmp_path / "home")}


def target(env):
    return os.path.join(env["HARNESS_HOME"], FILE_RELATIVE)


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def leftovers(env):
    return [n for n in os.listdir(os.path.dirname(target(env))) if n != "anthropic-oauth"]


# -- store_token ----------------------------------------------------------------------

def test_creates_directory_0700_and_file_0600_with_the_token(env):
    path = store.store_token(Token(GOOD), env)
    assert str(path) == target(env)
    assert mode(os.path.dirname(path)) == 0o700 and mode(path) == 0o600
    assert open(path).read() == GOOD + "\n"
    assert leftovers(env) == []


def test_existing_file_is_refused_without_replace_and_kept(env):
    store.store_token(Token(GOOD), env)
    with pytest.raises(FileExistsError):
        store.store_token(Token(OTHER), env)
    assert open(target(env)).read() == GOOD + "\n"


def test_replace_swaps_the_value(env):
    store.store_token(Token(GOOD), env)
    store.store_token(Token(OTHER), env, replace=True)
    assert open(target(env)).read() == OTHER + "\n" and mode(target(env)) == 0o600 and leftovers(env) == []


def test_replace_is_atomic_the_target_is_always_old_or_new(env, monkeypatch):
    store.store_token(Token(GOOD), env)
    seen = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        seen.append(("before-rename", open(target(env)).read()))   # the new file is only a temp so far
        return real_fsync(fd)

    def replace(src, dst):
        real_replace(src, dst)
        seen.append(("after-rename", open(target(env)).read()))

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    store.store_token(Token(OTHER), env, replace=True)
    assert seen[0] == ("before-rename", GOOD + "\n")
    assert ("after-rename", OTHER + "\n") in seen


@pytest.mark.parametrize("which", ["fsync", "replace"])
def test_a_failed_write_leaves_no_temp_file_and_keeps_the_old_value(env, monkeypatch, which):
    store.store_token(Token(GOOD), env)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(os, which, boom)
    with pytest.raises(OSError, match="disk full") as exc:
        store.store_token(Token(OTHER), env, replace=True)
    monkeypatch.undo()
    assert OTHER not in str(exc.value)
    assert open(target(env)).read() == GOOD + "\n" and leftovers(env) == []


def test_a_failed_first_write_leaves_no_credential(env, monkeypatch):
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("nope")))
    with pytest.raises(OSError):
        store.store_token(Token(GOOD), env)
    monkeypatch.undo()
    assert not os.path.exists(target(env)) and leftovers(env) == []


def test_loose_existing_directory_is_tightened(env):
    os.makedirs(os.path.dirname(target(env)), mode=0o755)
    os.chmod(os.path.dirname(target(env)), 0o755)
    store.store_token(Token(GOOD), env)
    assert mode(os.path.dirname(target(env))) == 0o700


def test_symlinked_directory_is_refused(env, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    os.makedirs(env["HARNESS_HOME"])
    os.symlink(other, os.path.join(env["HARNESS_HOME"], "credentials"))
    with pytest.raises(safefs.UnsafePathError):
        store.store_token(Token(GOOD), env)
    assert os.listdir(other) == []


def test_symlinked_target_is_refused_even_with_replace(env, tmp_path):
    real = tmp_path / "real-secret"
    real.write_text("keep me")
    os.makedirs(os.path.dirname(target(env)))
    os.symlink(real, target(env))
    with pytest.raises(safefs.UnsafePathError):
        store.store_token(Token(GOOD), env, replace=True)
    assert real.read_text() == "keep me"


# -- remove_file ----------------------------------------------------------------------

def test_remove_file(env):
    assert store.remove_file(env) is False
    store.store_token(Token(GOOD), env)
    assert store.remove_file(env) is True and not os.path.exists(target(env))


def test_remove_unlinks_a_symlink_but_never_its_target(env, tmp_path):
    real = tmp_path / "real"
    real.write_text("keep me")
    os.makedirs(os.path.dirname(target(env)))
    os.symlink(real, target(env))
    assert store.remove_file(env) is True
    assert real.read_text() == "keep me" and not os.path.lexists(target(env))


# -- file_status ----------------------------------------------------------------------

def test_status_of_a_good_file_never_contains_the_value(env):
    store.store_token(Token(GOOD), env)
    st = store.file_status(env, now=lambda: os.stat(target(env)).st_mtime + 3 * 86400)
    assert st.exists and st.safe and st.valid and st.problem == ""
    assert st.age_days == pytest.approx(3.0)
    assert GOOD not in repr(st)


def test_status_absent(env):
    st = store.file_status(env)
    assert not st.exists and not st.valid and st.age_days is None


def test_status_reports_loose_permissions_without_the_value(env):
    store.store_token(Token(GOOD), env)
    os.chmod(target(env), 0o644)
    st = store.file_status(env)
    assert st.exists and not st.safe and not st.valid and "chmod 600" in st.hint
    assert GOOD not in repr(st)


def test_status_reports_an_invalid_value_without_echoing_it(env):
    os.makedirs(os.path.dirname(target(env)), mode=0o700)
    with open(target(env), "w") as f:
        f.write("sk-ant-api03-SECRETSECRET\n")
    os.chmod(target(env), 0o600)
    st = store.file_status(env)
    assert st.safe and not st.valid and "API key" in st.problem and "SECRETSECRET" not in repr(st)


# -- keychain helpers -----------------------------------------------------------------

class Security:
    def __init__(self, rc=0, raises=False):
        self.rc, self.raises, self.calls = rc, raises, []

    def run(self, argv, *, input=None, timeout=None, max_bytes=None):
        self.calls.append(list(argv))
        if self.raises:
            raise SandboxError("no security binary")
        return ProcResult(self.rc, b"keychain: attributes\n" if self.rc == 0 else b"", b"")


def test_keychain_exists_asks_for_attributes_only_never_the_password():
    sec = Security(0)
    assert store.keychain_item_exists(sec, "me") is True
    argv = sec.calls[0]
    assert argv == ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", "me"]
    assert not {"-w", "-g"} & set(argv)
    assert store.keychain_item_exists(Security(44), "me") is False
    assert store.keychain_item_exists(Security(raises=True), "me") is False


def test_keychain_delete_uses_no_secret_and_reports_the_outcome():
    sec = Security(0)
    assert store.delete_keychain_item(sec, "me") is True
    assert sec.calls[0] == ["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", "me"]
    assert store.delete_keychain_item(Security(44), "me") is False
    assert store.delete_keychain_item(Security(raises=True), "me") is False
