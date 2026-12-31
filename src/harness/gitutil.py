"""Small wrappers over the ``git`` CLI used to read the base commit.

All reads are from a commit SHA, never the working tree (design D1, D6).
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


class GitError(Exception):
    """A git command failed or the directory is not a usable repository."""


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    type: str
    sha: str

    @property
    def is_regular_file(self) -> bool:
        return self.type == "blob" and self.mode in ("100644", "100755")


def _git(repo: Path, *args: str) -> bytes:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            check=False,
        )
    except OSError as exc:  # git not installed, bad cwd
        raise GitError(f"cannot run git: {exc}") from exc
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip() or f"exit {proc.returncode}"
        raise GitError(f"git {' '.join(args)}: {msg}")
    return proc.stdout


def repo_root(start: Path) -> Path:
    out = _git(start, "rev-parse", "--show-toplevel").decode().strip()
    return Path(out)


def head_sha(repo: Path) -> str:
    """Return the full SHA of HEAD. Raises ``GitError`` outside a repo or with no commit."""
    return _git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()


def tree_entry(repo: Path, sha: str, path: str) -> TreeEntry | None:
    """Return the entry for ``path`` in commit ``sha``, or None if absent."""
    out = _git(repo, "ls-tree", "--full-tree", sha, "--", path).decode("utf-8", "replace")
    line = out.strip("\n")
    if not line:
        return None
    meta, _, _name = line.partition("\t")
    mode, typ, obj = meta.split(" ")
    return TreeEntry(mode, typ, obj)


def show_blob(repo: Path, sha: str, path: str) -> bytes:
    return _git(repo, "show", f"{sha}:{path}")


@dataclass(frozen=True)
class TreeItem:
    mode: str
    type: str
    sha: str
    path: str

    @property
    def is_symlink(self) -> bool:
        return self.mode == "120000"

    @property
    def is_submodule(self) -> bool:
        return self.type == "commit"


def list_tree(repo: Path, sha: str, limit: int = 200_000) -> tuple[list[TreeItem], bool]:
    """Every file entry of commit ``sha`` (``ls-tree -r``), stopping once there are more than ``limit``.

    Returns the entries and whether the listing was cut short. Streams the output so a huge tree is never
    held in memory; the git process is stopped once the limit is reached.
    """
    try:
        proc = subprocess.Popen(["git", "-C", str(repo), "ls-tree", "-r", "-z", "--full-tree", sha],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise GitError(f"cannot run git: {exc}") from exc
    items: list[TreeItem] = []
    truncated = False
    pending = b""
    assert proc.stdout is not None
    try:
        while not truncated:
            chunk = proc.stdout.read(1 << 16)
            if not chunk:
                break
            pending += chunk
            *records, pending = pending.split(b"\0")
            for rec in records:
                meta, _, name = rec.partition(b"\t")
                mode, typ, obj = meta.decode("ascii", "replace").split(" ")
                items.append(TreeItem(mode, typ, obj, name.decode("utf-8", "surrogateescape")))
                if len(items) > limit:
                    items.pop()
                    truncated = True
                    break
    finally:
        if truncated:
            proc.kill()
        proc.stdout.close()
        stderr = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
        if proc.stderr:
            proc.stderr.close()
        code = proc.wait()
    if not truncated and code != 0:
        raise GitError(f"git ls-tree {sha}: {stderr or f'exit {code}'}")
    if not truncated and pending.strip(b"\0"):
        raise GitError("git ls-tree produced a partial record")
    return items, truncated


def status_paths(repo: Path, paths: list[str]) -> list[tuple[str, str]]:
    """``(status, path)`` for each of ``paths`` that differs from HEAD in the working tree or index.

    Literal pathspecs; untracked files show as ``??``. Read-only.
    """
    if not paths:
        return []
    specs = [f":(literal){p}" for p in paths]
    out = _git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=normal", "--", *specs)
    entries: list[tuple[str, str]] = []
    parts = out.split(b"\0")
    i = 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if len(rec) < 4:
            continue
        status, path = rec[:2].decode("ascii", "replace").strip(), rec[3:].decode("utf-8", "surrogateescape")
        if rec[0:1] in (b"R", b"C"):          # a rename or copy is followed by the original path
            i += 1
        entries.append((status or "?", path))
    return entries


def blob_size(repo: Path, obj: str) -> int:
    """Size in bytes of a blob object, without reading it."""
    return int(_git(repo, "cat-file", "-s", obj).decode().strip())


def cat_blob(repo: Path, obj: str) -> bytes:
    """The bytes of a blob object (by object id, as listed by :func:`list_tree`)."""
    return _git(repo, "cat-file", "blob", obj)
