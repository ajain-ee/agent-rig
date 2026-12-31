"""Build ``harness/<slug>`` on the host from the stored patch (design D8, D9, D11; spec branch-builder).

The branch is what was gated: the stored ``patch-<n>.diff`` goes through the same intake as the gate (so protected
paths are restored the same way), the tree must equal the SHA recorded when it was gated, and only then is a
commit made. The new objects reach the user's repository through ``pack-objects`` and ``unpack-objects``, and the
ref is created atomically (an all-zero old value means "must not exist"). ``HEAD``, the index, the working tree,
other refs and configuration are never touched, and the writer VM's ``.git`` is never read.
"""

from __future__ import annotations

import os
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from . import safefs
from .gate.intake import PatchRejected, prepare_candidate

IDENTITY_NAME = "harness"
IDENTITY_EMAIL = "harness@localhost"
SLUG_MAX = 40
SUBJECT_MAX = 72
REF_PREFIX = "refs/heads/"


class BranchError(Exception):
    """The branch could not be built. The run ends ``ESCALATE(infra)`` and keeps the patch."""


@dataclass(frozen=True)
class Branch:
    name: str
    commit: str
    tree_sha: str


def slug(task: str) -> str:
    """Lowercase ASCII from the task's first line: ``[a-z0-9-]`` only, at most 40 characters, never empty."""
    lines = task.strip().splitlines()
    first = lines[0] if lines else ""
    text = re.sub(r"[^a-z0-9]+", "-", first.lower()).strip("-")[:SLUG_MAX].strip("-")
    return text or "task"


def subject(task: str) -> str:
    lines = task.strip().splitlines()
    first = "".join(c for c in (lines[0] if lines else "") if unicodedata.category(c)[0] != "C")
    return first.strip()[:SUBJECT_MAX].strip() or "harness task"


def commit_message(task: str, run_id: str, verdict: str, tree_sha: str) -> str:
    """The task's first line and run facts. Text the agent wrote never goes in (design D9)."""
    return f"{subject(task)}\n\nRun: {run_id}\nVerdict: {verdict}\nGated tree: {tree_sha}\n"


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_ATTR_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0"})
    return env


def _git(repo: Path, env: dict[str, str], *args: str, input: bytes | None = None,
         ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(repo), *args],
                              input=input, capture_output=True, env=env, check=False)
    except OSError as exc:
        raise BranchError(f"cannot run git: {exc}") from exc
    if proc.returncode not in ok:
        tail = " | ".join(proc.stderr.decode("utf-8", "replace").strip().splitlines()[-2:])[:300]
        raise BranchError(f"git {args[0]} failed ({proc.returncode}): {tail}")
    return proc


def _ref_exists(repo: Path, env: dict[str, str], name: str) -> bool:
    return _git(repo, env, "show-ref", "--verify", "--quiet", REF_PREFIX + name, ok=(0, 1)).returncode == 0


def _valid_ref(repo: Path, env: dict[str, str], name: str) -> bool:
    return _git(repo, env, "check-ref-format", REF_PREFIX + name, ok=(0, 1)).returncode == 0


def build_branch(repo: Path, run, *, patch_n: int, expected_tree: str, verdict_label: str,
                 protected: Sequence[str] = (), generated: Sequence[str] = (), may_change: Sequence[str] = (),
                 when: datetime | None = None) -> Branch:
    """Build and create the branch. Raises :class:`BranchError`; on any failure no ref is left behind."""
    repo = Path(repo)
    try:
        patch = safefs.safe_path(run.root, run.rel / f"patch-{patch_n}.diff").read_bytes()
    except (OSError, safefs.UnsafePathError) as exc:
        raise BranchError(f"patch-{patch_n}.diff cannot be read: {exc}") from exc
    when = when or run.started_at or datetime.now(timezone.utc)
    stamp = f"{int(when.timestamp())} +0000"
    env = _clean_env()
    try:
        cand = prepare_candidate(repo, run.base_sha, patch, protected=protected, generated=generated,
                                 may_change=may_change, scanner=None)
    except PatchRejected as exc:
        raise BranchError(f"the stored patch is no longer accepted by intake: {exc.reason}") from exc
    with cand:
        tree = cand.result.tree_sha
        if tree != expected_tree:
            raise BranchError(f"the rebuilt tree {tree} differs from the gated tree {expected_tree}")
        cenv = {**cand.git_env, "GIT_AUTHOR_NAME": IDENTITY_NAME, "GIT_AUTHOR_EMAIL": IDENTITY_EMAIL,
                "GIT_COMMITTER_NAME": IDENTITY_NAME, "GIT_COMMITTER_EMAIL": IDENTITY_EMAIL,
                "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
        message = commit_message(run.task, run.run_id, verdict_label, tree).encode("utf-8")
        commit = _git(repo, cenv, "commit-tree", tree, "-p", run.base_sha, "-F", "-",
                      input=message).stdout.decode().strip()
        objects = _git(repo, cand.git_env, "rev-list", "--objects", commit, "--not", run.base_sha).stdout
        pack = _git(repo, cand.git_env, "pack-objects", "--stdout", input=objects).stdout
    _git(repo, env, "unpack-objects", "-q", input=pack)
    return Branch(_create_ref(repo, env, run, commit), commit, tree)


def _create_ref(repo: Path, env: dict[str, str], run, commit: str) -> str:
    base = f"harness/{slug(run.task)}"
    names = [base, f"{base}-{run.run_id.rsplit('-', 1)[-1]}"]
    for name in names:
        if not _valid_ref(repo, env, name):
            raise BranchError(f"{name!r} is not a valid branch name")
        if _ref_exists(repo, env, name):
            continue
        proc = _git(repo, env, "update-ref", REF_PREFIX + name, commit, "0" * len(commit), ok=(0, 128))
        if proc.returncode == 0:
            return name
        if not _ref_exists(repo, env, name):     # not a name clash: a real failure
            tail = proc.stderr.decode("utf-8", "replace").strip()[-200:]
            raise BranchError(f"could not create {name}: {tail}")
    raise BranchError(f"the branch names {', '.join(names)} are all taken")
