"""Storing, inspecting and removing the model credential (design D3 to D6).

The harness writes the protected file itself, so the token is never on a command
line. Nothing here returns or logs the token value.
"""

from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from .. import safefs
from ..runstore import store_root
from ..sandbox.base import Runner, SandboxError
from .credential import (KEYCHAIN_SERVICE, KEYCHAIN_TIMEOUT, CredentialInvalid, Token, _from_file,
                         credential_file, validate)

DIR_NAME = "credentials"
FILE_NAME = "anthropic-oauth"
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
SECONDS_PER_DAY = 86400.0


def _env(env: Mapping[str, str] | None) -> dict[str, str] | None:
    return dict(env) if env is not None else None


def store_token(token: Token, env: Mapping[str, str] | None = None, *, replace: bool = False) -> Path:
    """Write ``token`` to the credential file: ``0700`` directory, ``0600`` file, atomic replace.

    Raises ``FileExistsError`` if a file exists and ``replace`` is false, and
    ``safefs.UnsafePathError`` for a symlinked directory or target. A failure
    leaves neither a partial credential nor a temporary file.
    """
    root = store_root(_env(env))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = safefs.make_dir(root, DIR_NAME, exclusive=False)
    if directory.stat().st_mode & 0o077:
        os.chmod(directory, 0o700)
    target = safefs.safe_path(root, Path(DIR_NAME) / FILE_NAME)
    if os.path.lexists(target) and not replace:
        raise FileExistsError(str(target))

    tmp = directory / f".{FILE_NAME}.{secrets.token_hex(6)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(token.reveal().encode("utf-8") + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:  # make the rename durable; not every filesystem allows opening a directory
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass
    return target


def remove_file(env: Mapping[str, str] | None = None) -> bool:
    """Delete the credential file without following a symlink. True if something was removed."""
    path = credential_file(_env(env))
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    os.unlink(path)  # unlinks a symlink itself, never its target
    return True


@dataclass(frozen=True)
class FileStatus:
    """What can be said about the credential file without revealing it."""

    path: Path
    exists: bool
    safe: bool = True          # permissions, owner, not a symlink
    valid: bool = False        # the value is a subscription token
    problem: str = ""
    hint: str = ""
    age_days: float | None = None


def file_status(env: Mapping[str, str] | None = None, *,
                now: Callable[[], float] = time.time) -> FileStatus:
    path = credential_file(_env(env))
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return FileStatus(path, exists=False)
    age = max(0.0, (now() - st.st_mtime) / SECONDS_PER_DAY)
    try:
        value = _from_file(path)
    except CredentialInvalid as exc:
        return FileStatus(path, True, safe=False, problem=str(exc), hint=exc.hint, age_days=age)
    try:
        validate(value or "", "file")
    except CredentialInvalid as exc:
        return FileStatus(path, True, safe=True, valid=False, problem=str(exc), hint=exc.hint, age_days=age)
    return FileStatus(path, True, safe=True, valid=True, age_days=age)


def keychain_item_exists(runner: Runner, user: str) -> bool:
    """Is there a keychain item? Asks for attributes only (no ``-w``), so no secret is read."""
    try:
        res = runner.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", user],
                         timeout=KEYCHAIN_TIMEOUT, max_bytes=4096)
    except SandboxError:
        return False
    return res.returncode == 0 and not res.timed_out


def delete_keychain_item(runner: Runner, user: str) -> bool:
    """Delete the keychain item. ``security delete-generic-password`` takes no secret."""
    try:
        res = runner.run(["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", user],
                         timeout=KEYCHAIN_TIMEOUT, max_bytes=4096)
    except SandboxError:
        return False
    return res.returncode == 0
