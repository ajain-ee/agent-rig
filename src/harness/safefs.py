"""Host file operations that refuse symlinks and escapes (design D11).

Every write into the run store goes through this module. A path is given as a
root plus a relative path. It is refused when it is absolute, contains ``..``,
or when any component below the root (including the target) is a symlink.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePath

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
DIR_MODE = 0o700
FILE_MODE = 0o600


class UnsafePathError(OSError):
    """A path was refused: symlink, escape, or malformed."""


def _parts(rel: str | PurePath) -> tuple[str, ...]:
    p = PurePath(rel)
    if p.is_absolute() or p.anchor:
        raise UnsafePathError(f"absolute path refused: {rel}")
    parts = p.parts
    if not parts:
        raise UnsafePathError("empty path refused")
    for part in parts:
        if part in ("", ".", ".."):
            raise UnsafePathError(f"path component {part!r} refused: {rel}")
        if "\x00" in part:
            raise UnsafePathError("NUL in path refused")
    return parts


def _refuse_symlink(path: Path) -> bool:
    """Return True if ``path`` exists (as a non-symlink); raise if it is a symlink."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        raise UnsafePathError(f"symlink refused: {path}")
    return True


def safe_path(root: Path, rel: str | PurePath) -> Path:
    """Validate ``rel`` under ``root`` and return the joined path.

    No component below ``root`` may be a symlink. Components that do not exist
    yet are fine.
    """
    root = Path(root)
    current = root
    for part in _parts(rel):
        current = current / part
        _refuse_symlink(current)
    resolved_root = root.resolve()
    if not (current.resolve() == resolved_root or resolved_root in current.resolve().parents):
        raise UnsafePathError(f"path escapes root: {rel}")
    return current


def make_dir(root: Path, rel: str | PurePath, *, exclusive: bool = True) -> Path:
    """Create ``root/rel``, making missing parents. Refuses symlinks.

    With ``exclusive`` the final directory must not already exist
    (``FileExistsError``); parents may.
    """
    root = Path(root)
    parts = _parts(rel)
    current = root
    for i, part in enumerate(parts):
        current = current / part
        last = i == len(parts) - 1
        exists = _refuse_symlink(current)
        if exists:
            if last and exclusive:
                raise FileExistsError(str(current))
            if not current.is_dir():
                raise NotADirectoryError(str(current))
            continue
        try:
            os.mkdir(current, DIR_MODE)
        except FileExistsError:
            if last and exclusive:
                raise
            _refuse_symlink(current)          # another process made it first: accept a real directory only
    return safe_path(root, rel)


def write_new(root: Path, rel: str | PurePath, data: str | bytes, *, mode: int = FILE_MODE) -> Path:
    """Create a new file with ``data``. Fails if anything exists at the path. ``mode`` is the file mode
    (the run store's 0600 by default; the umask still applies)."""
    path = safe_path(root, rel)
    if _refuse_symlink(path):
        raise FileExistsError(str(path))
    payload = data.encode("utf-8") if isinstance(data, str) else data
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(payload)
        fh.flush()
    return path


def remove_file(root: Path, rel: str | PurePath) -> None:
    """Delete a regular file under ``root`` if it exists. A symlink is removed, never followed."""
    path = safe_path(root, rel)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def append_text(root: Path, rel: str | PurePath, text: str) -> Path:
    """Append ``text`` to a file (created if missing), flushing before return."""
    path = safe_path(root, rel)
    _refuse_symlink(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _NOFOLLOW, FILE_MODE)
    with os.fdopen(fd, "ab") as fh:
        fh.write(text.encode("utf-8"))
        fh.flush()
    return path
