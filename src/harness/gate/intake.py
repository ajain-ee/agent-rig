"""Host-side handling of an untrusted patch (design D11, D12, D13).

The patch comes from a writer VM, so nothing in it is trusted. It is applied to a
**temporary git index and object directory** (the user's repo and worktree are never
written), validated through git's structured output (``diff-tree --raw``, not diff text),
has protected paths restored in that index, and is then turned into plain files by this
module itself. ``git archive`` is avoided on purpose: the candidate's own ``.gitattributes``
could change what it emits (``export-ignore``, ``export-subst``).

Usage::

    with prepare_candidate(repo, base_sha, patch, protected=..., may_change=...) as cand:
        cand.result.tree_sha, cand.result.restored, cand.result.secrets ...
        cand.materialize(empty_dir)        # plain files, no symlinks created from the patch
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .. import safefs
from .paths import DEFAULT_PROTECTED, is_lockfile, matches_any
from .secrets import Scanner, ScanError, gitleaks_scanner, new_secrets

MAX_PATCH_BYTES = 50 * 1024 * 1024
MODE_SYMLINK = "120000"
MODE_SUBMODULE = "160000"
MODE_EXEC = "100755"

# How the writer VM produces the patch (PRD §7 step 10). Staging first includes untracked files.
EXTRACT_SCRIPT = ('git add -A && git -c core.quotepath=off diff --cached --binary --full-index '
                  '--no-ext-diff --no-textconv "$1"')


def extract_command(base_sha: str) -> list[str]:
    """argv for an ``exec`` in the writer VM that prints the patch for the work since ``base_sha``."""
    if not base_sha or not all(c in "0123456789abcdef" for c in base_sha.lower()):
        raise ValueError(f"not a commit sha: {base_sha!r}")
    return ["sh", "-c", EXTRACT_SCRIPT, "sh", base_sha]


#: Why a patch was rejected, for the caller (S6): ``agent`` is something the agent did and can undo,
#: ``size`` is over the cap, ``apply`` does not apply to the base commit, ``other`` is a fault on our side.
KIND_AGENT = "agent"
KIND_SIZE = "size"
KIND_APPLY = "apply"
KIND_OTHER = "other"


class PatchRejected(Exception):
    """The patch is unsafe, too large or does not apply. ``kind`` tells the caller what it means."""

    def __init__(self, reason: str, kind: str = KIND_OTHER):
        self.reason = reason
        self.kind = kind
        super().__init__(reason)


@dataclass(frozen=True)
class Finding:
    kind: str
    message: str
    blocking: bool = False


@dataclass(frozen=True)
class Change:
    path: str
    status: str          # A, M, D, T
    old_mode: str
    new_mode: str
    old_sha: str
    new_sha: str


@dataclass(frozen=True)
class IntakeResult:
    base_sha: str
    tree_sha: str
    changes: tuple[Change, ...]
    restored: tuple[str, ...]
    findings: tuple[Finding, ...]
    secrets: tuple[str, ...]
    diff_size: int

    def to_jsonable(self) -> dict:
        return {
            "base_sha": self.base_sha, "tree_sha": self.tree_sha, "restored": list(self.restored),
            "changed": [{"path": c.path, "status": c.status} for c in self.changes],
            "findings": [{"kind": f.kind, "message": f.message, "blocking": f.blocking} for f in self.findings],
            "secrets": list(self.secrets), "diff_size": self.diff_size,
        }


class _Git:
    def __init__(self, repo: Path, env: dict[str, str]):
        self.repo, self.env = repo, env

    def run(self, *args: str, input: bytes | None = None, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
                                   "-c", "apply.whitespace=nowarn", "-C", str(self.repo), *args],
                                  input=input, capture_output=True, env=self.env, check=False)
        except OSError as exc:
            raise PatchRejected(f"cannot run git: {exc}") from exc
        if proc.returncode not in ok:
            msg = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            raise _GitFailed(f"git {args[0]} failed ({proc.returncode}): {' | '.join(msg[-3:])[:300]}")
        return proc

    def out(self, *args: str, input: bytes | None = None) -> bytes:
        return self.run(*args, input=input).stdout


class _GitFailed(Exception):
    pass


def _safe_repo_path(path: str) -> bool:
    if not path or path.startswith("/") or "\x00" in path or "\n" in path:
        return False
    return all(part not in ("", ".", "..") and part.lower() != ".git" for part in path.split("/"))


def _parse_raw(data: bytes) -> list[Change]:
    parts = data.split(b"\0")
    changes: list[Change] = []
    i = 0
    while i + 1 < len(parts) and parts[i].startswith(b":"):
        old_mode, new_mode, old_sha, new_sha, status = parts[i][1:].decode().split(" ")
        path = parts[i + 1].decode("utf-8", "surrogateescape")
        changes.append(Change(path, status[0], old_mode, new_mode, old_sha, new_sha))
        i += 2
    return changes


def _parse_numstat(data: bytes) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for rec in data.split(b"\0"):
        if not rec:
            continue
        added, deleted, path = rec.decode("utf-8", "surrogateescape").split("\t", 2)
        sizes[path] = 0 if added == "-" else int(added) + int(deleted)   # binary files count 0 lines
    return sizes


@dataclass
class Candidate:
    """A validated candidate tree. Holds temporary git state until :meth:`close`."""

    result: IntakeResult
    _git: _Git = field(repr=False)
    _tmp: Path = field(repr=False)

    def __enter__(self) -> "Candidate":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    @property
    def git_env(self) -> dict[str, str]:
        """The isolated git environment of this candidate (temporary index and object directory, no user config)."""
        return dict(self._git.env)

    def read(self, path: str) -> bytes | None:
        """File content in the candidate tree, or None."""
        return _read_blob(self._git, self.result.tree_sha, path)

    def materialize(self, dest: Path) -> None:
        _materialize(self._git, self.result.tree_sha, dest)


def _read_blob(git: _Git, tree: str, path: str) -> bytes | None:
    proc = git.run("cat-file", "blob", f"{tree}:{path}", ok=(0, 128))
    return proc.stdout if proc.returncode == 0 else None


def _repo_objects(repo: Path) -> str:
    common = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, check=False)
    if common.returncode != 0:
        raise PatchRejected("not a git repository")
    return os.path.join(common.stdout.decode().strip(), "objects")


def _git_env(repo: Path, tmp: Path) -> dict[str, str]:
    objects = tmp / "objects"
    objects.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({
        "GIT_INDEX_FILE": str(tmp / "index"),
        "GIT_OBJECT_DIRECTORY": str(objects),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": _repo_objects(repo),
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
    })
    return env


def prepare_candidate(repo: Path, base_sha: str, patch: bytes, *,
                      protected: Sequence[str] = (), generated: Sequence[str] = (),
                      may_change: Sequence[str] = (), scanner: Scanner | None | str = "auto",
                      locked: Sequence[str] = ()) -> Candidate:
    """Validate ``patch`` against ``base_sha`` and build the candidate tree.

    Raises :class:`PatchRejected`. ``scanner`` is a secret scanner, None for "not installed",
    or ``"auto"`` to look for ``gitleaks`` on PATH. A ``locked`` path is protected and ``may_change`` cannot
    opt it out (the recipe's setup script).
    """
    if len(patch) > MAX_PATCH_BYTES:
        raise PatchRejected(f"patch is larger than {MAX_PATCH_BYTES // (1024 * 1024)} MiB", KIND_SIZE)
    tmp = Path(tempfile.mkdtemp(prefix="harness-intake-"))
    try:
        git = _Git(Path(repo), _git_env(Path(repo), tmp))
        result = _build(git, base_sha, patch, protected, generated, may_change, scanner, locked)
        return Candidate(result, git, tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _build(git: _Git, base_sha: str, patch: bytes, protected: Sequence[str],
           generated: Sequence[str], may_change: Sequence[str], scanner,
           locked: Sequence[str] = ()) -> IntakeResult:
    try:
        base_commit = git.out("rev-parse", "--verify", f"{base_sha}^{{commit}}").decode().strip()
        base_tree = git.out("rev-parse", "--verify", f"{base_commit}^{{tree}}").decode().strip()
        git.run("read-tree", base_commit)
        if patch.strip():
            try:
                git.run("apply", "--cached", "--binary", "-", input=patch)
            except _GitFailed as exc:
                raise PatchRejected(f"patch does not apply to the base commit: {exc}", KIND_APPLY) from exc
        tree = git.out("write-tree").decode().strip()
        raw = _parse_raw(git.out("diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", base_tree, tree))

        protected_all = (*DEFAULT_PROTECTED, *protected)
        findings: list[Finding] = []
        restored: list[str] = []
        for c in raw:
            if not _safe_repo_path(c.path):
                raise PatchRejected(f"path outside the repo or unsafe: {c.path!r}", KIND_AGENT)
            if MODE_SUBMODULE in (c.old_mode, c.new_mode):
                raise PatchRejected(f"submodule change: {c.path}", KIND_AGENT)
            if c.new_mode == MODE_SYMLINK:
                raise PatchRejected(f"symlink in patch: {c.path}", KIND_AGENT)
            is_protected = matches_any(protected_all, c.path)
            opted_in = matches_any(may_change, c.path) and c.path not in locked
            if is_protected and not opted_in:
                restored.append(c.path)
                continue
            if is_protected:
                findings.append(Finding("protected-path-changed", f"{c.path} changed (opted in with may_change)"))
            if c.new_mode == MODE_EXEC and c.old_mode != MODE_EXEC and not opted_in:
                raise PatchRejected(f"executable bit set on {c.path} (not opted in with may_change)", KIND_AGENT)

        if restored:
            _restore(git, base_commit, restored)
            tree = git.out("write-tree").decode().strip()
            raw = _parse_raw(git.out("diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev",
                                     base_tree, tree))
        if any(c.path.rsplit("/", 1)[-1] == "pyproject.toml" for c in raw):
            findings.append(Finding("build-config-changed", "pyproject.toml changed"))

        sizes = _parse_numstat(git.out("diff-tree", "-r", "-z", "--numstat", "--no-renames", base_tree, tree))
        diff_size = sum(n for p, n in sizes.items() if not is_lockfile(p) and not matches_any(generated, p))

        secrets, scan_findings = _scan(git, base_tree, tree, raw, scanner)
        findings.extend(scan_findings)
        return IntakeResult(base_commit, tree, tuple(raw), tuple(sorted(restored)), tuple(findings),
                            tuple(secrets), diff_size)
    except _GitFailed as exc:
        raise PatchRejected(str(exc)) from exc


def _restore(git: _Git, base_commit: str, paths: Sequence[str]) -> None:
    """Put each path back to its base state in the temporary index (remove it if base lacks it)."""
    lines: list[bytes] = []
    for path in paths:
        out = git.out("ls-tree", "-z", "--full-tree", base_commit, "--", path)
        if out:
            meta = out.split(b"\t", 1)[0].decode().split(" ")
            lines.append(f"{meta[0]} {meta[2]}\t".encode() + path.encode("utf-8", "surrogateescape") + b"\0")
        else:
            git.run("update-index", "--force-remove", "--", path)
    if lines:
        git.run("update-index", "-z", "--index-info", input=b"".join(lines))


def _scan(git: _Git, base_tree: str, tree: str, raw: Sequence[Change], scanner):
    if scanner == "auto":
        scanner = gitleaks_scanner()
    touched = [c for c in raw if c.status in ("A", "M", "T") and c.new_mode != MODE_SYMLINK]
    if not touched:
        return [], []
    if scanner is None:
        return [], [Finding("secret-scan-unavailable", "gitleaks is not installed; the patch was not scanned for secrets")]
    new_files, old_files = {}, {}
    for c in touched:
        data = _read_blob(git, tree, c.path)
        if data is not None:
            new_files[c.path] = data
        if c.old_mode != "000000":
            old = _read_blob(git, base_tree, c.path)
            if old is not None:
                old_files[c.path] = old
    try:
        return new_secrets(scanner, new_files, old_files), []
    except ScanError as exc:
        return [], [Finding("secret-scan-failed", f"secret scan failed: {exc}")]


def _materialize(git: _Git, tree: str, dest: Path) -> None:
    """Write the tree's files into the empty directory ``dest`` (never follows or creates links from a patch)."""
    dest = Path(dest)
    if not dest.is_dir() or dest.is_symlink() or any(dest.iterdir()):
        raise ValueError(f"destination must be an existing empty directory: {dest}")
    listing = git.out("ls-tree", "-r", "-z", "--full-tree", tree)
    entries = []
    for rec in listing.split(b"\0"):
        if not rec:
            continue
        meta, path = rec.split(b"\t", 1)
        mode, typ, sha = meta.decode().split(" ")
        entries.append((mode, typ, sha, path.decode("utf-8", "surrogateescape")))
    root = dest.resolve()
    made: set[str] = set()
    for start in range(0, len(entries), 500):
        batch = [e for e in entries[start:start + 500] if e[1] == "blob"]
        if not batch:
            continue
        proc = git.run("cat-file", "--batch", input="".join(f"{e[2]}\n" for e in batch).encode())
        data, pos = proc.stdout, 0
        for mode, _typ, sha, path in batch:
            nl = data.index(b"\n", pos)
            header = data[pos:nl].split(b" ")
            size = int(header[2])
            blob = data[nl + 1:nl + 1 + size]
            pos = nl + 1 + size + 1
            if not _safe_repo_path(path):
                raise PatchRejected(f"unsafe path in tree: {path!r}", KIND_AGENT)
            target = root / path
            parent = target.parent
            if str(parent) not in made:
                parent.mkdir(parents=True, exist_ok=True)
                rel = parent.relative_to(root)
                cur = root
                for part in rel.parts:
                    cur = cur / part
                    if cur.is_symlink():
                        raise PatchRejected(f"symlinked directory in tree: {path!r}", KIND_AGENT)
                made.add(str(parent))
            if mode == MODE_SYMLINK:           # a base symlink: kept as a link (it came from the host's own commit)
                os.symlink(blob.decode("utf-8", "surrogateescape"), target)
                continue
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o755 if mode == MODE_EXEC else 0o644)
            with os.fdopen(fd, "wb") as fh:
                fh.write(blob)
            os.chmod(target, 0o755 if mode == MODE_EXEC else 0o644)


def materialize_commit(repo: Path, commit: str, dest: Path) -> None:
    """Write a clean checkout of ``commit`` (the baseline's tree) into the empty directory ``dest``."""
    with tempfile.TemporaryDirectory(prefix="harness-checkout-") as tmp:
        git = _Git(Path(repo), _git_env(Path(repo), Path(tmp)))
        try:
            tree = git.out("rev-parse", "--verify", f"{commit}^{{tree}}").decode().strip()
            _materialize(git, tree, dest)
        except _GitFailed as exc:
            raise PatchRejected(str(exc)) from exc


def store_intake(root: Path, run_rel: Path, n: int, patch: bytes, result: IntakeResult) -> None:
    """Keep ``patch-<n>.diff`` and ``intake-<n>.json`` in the run folder (host-safe writes)."""
    safefs.write_new(root, run_rel / f"patch-{n}.diff", patch)
    safefs.write_new(root, run_rel / f"intake-{n}.json", json.dumps(result.to_jsonable(), indent=2) + "\n")


def forget_intake(root: Path, run_rel: Path, n: int) -> None:
    """Remove what :func:`store_intake` wrote, so a gate that is retried can store it again."""
    safefs.remove_file(root, run_rel / f"patch-{n}.diff")
    safefs.remove_file(root, run_rel / f"intake-{n}.json")
