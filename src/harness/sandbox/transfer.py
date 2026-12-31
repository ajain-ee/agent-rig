"""Host-side handling of files that came out of an untrusted VM (design D5).

``sbx cp`` has no size cap, and copying a directory recreates the VM's symlinks
on the host. So the adapter copies one named file into a private directory and
this module decides, without following links, whether the host may read it.
"""

from __future__ import annotations

import os
import secrets
import shutil
import stat
from pathlib import Path, PurePosixPath

from .. import safefs
from .base import UnsafeFileError

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_CHUNK = 1 << 16


def validate_file_name(name: str) -> str:
    """A plain file name: no separators, no ``.``/``..``, no NUL, not empty."""
    if (not name or name in (".", "..") or "/" in name or "\\" in name
            or "\x00" in name or name != name.strip()):
        raise UnsafeFileError(f"unsafe file name refused: {name!r}")
    return name


def validate_vm_dir(vm_dir: str) -> str:
    """An absolute POSIX directory path inside the VM, with no ``..``."""
    if not vm_dir or "\x00" in vm_dir or not vm_dir.startswith("/"):
        raise UnsafeFileError(f"VM path must be absolute: {vm_dir!r}")
    if ".." in PurePosixPath(vm_dir).parts:
        raise UnsafeFileError(f"VM path must not contain '..': {vm_dir!r}")
    return vm_dir


def make_private_dir(scratch: Path) -> Path:
    """A fresh empty directory (mode 0700) under ``scratch``."""
    rel = f"cp-{secrets.token_hex(8)}"
    return safefs.make_dir(Path(scratch), rel, exclusive=True)


def remove_tree(path: Path) -> None:
    """Remove a scratch directory. Never follows symlinks."""
    shutil.rmtree(path, ignore_errors=True)


def read_verified(directory: Path, name: str, max_bytes: int) -> bytes:
    """Read ``directory/name`` only if it is a regular file within ``max_bytes``.

    Raises :class:`UnsafeFileError` for a symlink, a directory, anything that is
    not a regular file, or a file over the cap. The type is checked on the open
    descriptor, so a swap between check and open cannot slip a link through.
    """
    path = Path(directory) / validate_file_name(name)
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        raise UnsafeFileError("file was not created on the host") from None
    if stat.S_ISLNK(before.st_mode):
        raise UnsafeFileError("symlink refused")
    if not stat.S_ISREG(before.st_mode):
        raise UnsafeFileError("not a regular file")
    if before.st_size > max_bytes:
        raise UnsafeFileError(f"file is {before.st_size} bytes, over the {max_bytes} byte cap")
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
    except OSError as exc:
        raise UnsafeFileError(f"cannot open without following links: {exc}") from None
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise UnsafeFileError("not a regular file")
        if st.st_size > max_bytes:
            raise UnsafeFileError(f"file is {st.st_size} bytes, over the {max_bytes} byte cap")
        data = bytearray()
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            data += chunk
            if len(data) > max_bytes:
                raise UnsafeFileError(f"file grew past the {max_bytes} byte cap")
    return bytes(data)
