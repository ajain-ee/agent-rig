"""Spec: model-credential."""

import os
import pickle

import pytest

from harness.injector.credential import (FILE_RELATIVE, KEYCHAIN_SERVICE, CredentialInvalid,
                                         CredentialNotFound, Token, load_token, validate)
from harness.sandbox.base import ProcResult, SandboxError

GOOD = "sk-ant-oat01-" + "A" * 40


class FakeSecurity:
    """The `security` CLI: returns a stored value, a miss (44), or no binary."""

    def __init__(self, value: str | None = None, *, missing_binary: bool = False):
        self.value, self.missing_binary, self.calls = value, missing_binary, []

    def run(self, argv, *, input=None, timeout=None, max_bytes=None):
        self.calls.append(list(argv))
        if self.missing_binary:
            raise SandboxError("cannot run 'security'")
        if self.value is None:
            return ProcResult(44, b"", b"The specified item could not be found in the keychain.\n")
        return ProcResult(0, (self.value + "\n").encode())


@pytest.fixture
def home(tmp_path):
    return {"HARNESS_HOME": str(tmp_path)}


def write_cred(home, value=GOOD, mode=0o600):
    path = os.path.join(home["HARNESS_HOME"], FILE_RELATIVE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(value + "\n")
    os.chmod(path, mode)
    return path


def test_keychain_wins_over_file(home):
    write_cred(home, "sk-ant-oat01-FROMFILE")
    token, source = load_token(runner=FakeSecurity(GOOD), env=home, user="me")
    assert source == "keychain" and token.reveal() == GOOD


def test_keychain_query_uses_service_and_user_and_never_the_token_in_argv(home):
    sec = FakeSecurity(GOOD)
    load_token(runner=sec, env=home, user="me")
    argv = sec.calls[0]
    assert argv[:2] == ["security", "find-generic-password"]
    assert argv[argv.index("-s") + 1] == KEYCHAIN_SERVICE and argv[argv.index("-a") + 1] == "me"
    assert GOOD not in argv


def test_file_fallback(home):
    write_cred(home)
    token, source = load_token(runner=FakeSecurity(None), env=home)
    assert source == "file" and token.reveal() == GOOD


def test_no_keychain_binary_falls_back_to_file(home):
    write_cred(home)
    _, source = load_token(runner=FakeSecurity(missing_binary=True), env=home)
    assert source == "file"


def test_environment_is_ignored(home, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-whatever")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", GOOD)
    with pytest.raises(CredentialNotFound):
        load_token(runner=FakeSecurity(None), env={**home, "CLAUDE_CODE_OAUTH_TOKEN": GOOD})


def test_loose_permissions_refused_with_fix_and_no_content(home):
    path = write_cred(home, mode=0o644)
    with pytest.raises(CredentialInvalid) as exc:
        load_token(runner=FakeSecurity(None), env=home)
    assert path in str(exc.value) and "chmod 600" in exc.value.hint
    assert GOOD not in str(exc.value) and GOOD not in exc.value.hint


def test_symlink_refused_without_following(home, tmp_path):
    real = tmp_path / "elsewhere"
    real.write_text(GOOD)
    os.chmod(real, 0o600)
    link = tmp_path / FILE_RELATIVE
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    with pytest.raises(CredentialInvalid, match="symlink"):
        load_token(runner=FakeSecurity(None), env=home)


def test_api_key_refused():
    with pytest.raises(CredentialInvalid, match="only a subscription token is supported") as exc:
        validate("sk-ant-api03-SECRETSECRET", "keychain")
    assert "SECRETSECRET" not in str(exc.value)


def test_other_shape_refused_and_not_echoed():
    with pytest.raises(CredentialInvalid, match="not a subscription token") as exc:
        validate("hunter2hunter2", "keychain")
    assert "hunter2" not in str(exc.value)


@pytest.mark.parametrize("value", ["", "   \n\t "])
def test_empty_refused(value):
    with pytest.raises(CredentialInvalid, match="empty credential"):
        validate(value, "keychain")


def test_whitespace_inside_refused():
    with pytest.raises(CredentialInvalid, match="whitespace"):
        validate(GOOD + " extra", "keychain")


def test_valid_token_is_stripped_and_redacted():
    token = validate("  " + GOOD + "\n", "keychain")
    assert token.reveal() == GOOD
    for text in (repr(token), str(token), f"{token}", f"{token!r}", repr([token])):
        assert GOOD not in text and "sk-ant" not in text
    with pytest.raises(TypeError):
        pickle.dumps(token)


def test_invalid_keychain_value_does_not_fall_back_to_file(home):
    write_cred(home)
    with pytest.raises(CredentialInvalid, match="API key"):
        load_token(runner=FakeSecurity("sk-ant-api03-x"), env=home)


def test_nothing_stored_gives_both_options_and_never_a_token_argument(home):
    with pytest.raises(CredentialNotFound) as exc:
        load_token(runner=FakeSecurity(None), env=home)
    hint = exc.value.hint
    assert hint.startswith("run `harness credential set`")
    assert "claude setup-token" in hint and "security add-generic-password" in hint
    assert "chmod 600" in hint and "anthropic-oauth" in hint
    assert "do not pass the token as an argument" in hint
    assert "sk-ant" not in hint


def test_token_has_no_attribute_dict():
    assert not hasattr(Token(GOOD), "__dict__")
