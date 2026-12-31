"""The real model credential: where it comes from and what it must look like (design D8).

Order: the macOS keychain, then a protected file. Never a repo file, ``.env`` or
environment variable: the real token must not be reachable by anything a repo or
a VM environment can set. Only a subscription token is accepted.

Nothing here puts the token in an exception message, ``repr`` or ``str``.
"""

from __future__ import annotations

import getpass
import os
import stat
from pathlib import Path
from typing import Mapping

from ..runstore import store_root
from ..sandbox.base import ProcResult, Runner, SandboxError
from ..sandbox.sbx import SubprocessRunner

KEYCHAIN_SERVICE = "harness-anthropic-oauth"
FILE_RELATIVE = Path("credentials") / "anthropic-oauth"
TOKEN_PREFIX = "sk-ant-oat"
API_KEY_PREFIX = "sk-ant-api"
KEYCHAIN_TIMEOUT = 15.0
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_MAX_FILE_BYTES = 4096

STORE_HINT = (
    "run `harness credential set`. By hand instead: run `claude setup-token`, then store the token with "
    f'`security add-generic-password -s {KEYCHAIN_SERVICE} -a "$USER" -w` (it prompts; do not pass '
    "the token as an argument), or put it in a file readable only by you: "
    "`mkdir -p ~/.harness/credentials && chmod 700 ~/.harness/credentials`, write the token to "
    "`~/.harness/credentials/anthropic-oauth`, then `chmod 600` it"
)


class CredentialError(Exception):
    """The credential is missing or unusable. ``hint`` says how to fix it."""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


class CredentialNotFound(CredentialError):
    """No source has a credential."""


class CredentialInvalid(CredentialError):
    """A credential exists but cannot be used: loose permissions, wrong type, empty."""


class Token:
    """A model credential. The value is only reachable through :meth:`reveal`."""

    __slots__ = ("_value",)

    def __init__(self, value: str):
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Token(<redacted>)"

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("a Token cannot be pickled")


def validate(value: str, source: str) -> Token:
    """Check the shape of a stored value and wrap it. Raises without echoing it."""
    value = value.strip()
    if not value:
        raise CredentialInvalid(f"empty credential in the {source}", STORE_HINT)
    if value.startswith(API_KEY_PREFIX):
        raise CredentialInvalid(
            f"the credential in the {source} is an API key; only a subscription token is supported",
            "create one with `claude setup-token` and store it instead")
    if not value.startswith(TOKEN_PREFIX):
        raise CredentialInvalid(
            f"the credential in the {source} is not a subscription token "
            f"(a subscription token starts with `{TOKEN_PREFIX}`)",
            "create one with `claude setup-token` and store it instead")
    if any(c.isspace() for c in value):
        raise CredentialInvalid(f"the credential in the {source} contains whitespace", STORE_HINT)
    return Token(value)


def credential_file(env: Mapping[str, str] | None = None) -> Path:
    return store_root(dict(env) if env is not None else None) / FILE_RELATIVE


def _from_keychain(runner: Runner, user: str) -> str | None:
    """The keychain value, or None when there is no usable keychain item."""
    argv = ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", user, "-w"]
    try:
        res: ProcResult = runner.run(argv, timeout=KEYCHAIN_TIMEOUT, max_bytes=_MAX_FILE_BYTES)
    except SandboxError:  # no `security` binary: not macOS
        return None
    if res.returncode != 0 or res.timed_out:
        return None
    return res.stdout.decode("utf-8", "replace")


def _from_file(path: Path) -> str | None:
    """The file's content, or None if absent. Refuses symlinks and open permissions."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise CredentialInvalid(f"{path} is a symlink; refusing to follow it",
                                f"replace it with a regular file: chmod 600 {path}")
    if not stat.S_ISREG(st.st_mode):
        raise CredentialInvalid(f"{path} is not a regular file", f"replace it and `chmod 600 {path}`")
    if st.st_uid != os.getuid():
        raise CredentialInvalid(f"{path} is not owned by you", f"`chown $USER {path}`")
    if st.st_mode & 0o077:
        raise CredentialInvalid(f"{path} is readable by other users", f"`chmod 600 {path}`")
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW)
    except OSError as exc:  # a symlink swapped in after the check, or a permission error
        raise CredentialInvalid(f"cannot read {path}: {exc.strerror}", f"`chmod 600 {path}`") from exc
    try:
        return os.read(fd, _MAX_FILE_BYTES + 1).decode("utf-8", "replace")
    finally:
        os.close(fd)


def load_token(*, runner: Runner | None = None, env: Mapping[str, str] | None = None,
               user: str | None = None) -> tuple[Token, str]:
    """Return ``(token, source)`` with source ``"keychain"`` or ``"file"``.

    ``env`` is only used to find ``$HARNESS_HOME``; credentials are never read from it.
    """
    runner = runner or SubprocessRunner()
    value = _from_keychain(runner, user or getpass.getuser())
    if value is not None:
        return validate(value, "keychain"), "keychain"
    path = credential_file(env)
    value = _from_file(path)
    if value is not None:
        return validate(value, f"file {path}"), "file"
    raise CredentialNotFound("no model credential found (checked the keychain and "
                             f"{path})", STORE_HINT)
