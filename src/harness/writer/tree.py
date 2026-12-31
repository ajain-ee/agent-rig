"""The writer's tree and its local one-commit repository (design D1, D4).

The host builds both from the base commit, never from the working tree. The VM gets no history and no
remote; the commit's SHA is recorded on the host and is the base of every extraction (design D2), so an
agent that commits or resets inside the VM cannot change what the host diffs against.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ..gate.intake import materialize_commit

#: Directories that dependency installs and caches create. They are kept out of the local repository's
#: index so ``git add -A`` in the VM never puts them in the patch (design D4).
EXCLUDES = (".venv/", "venv/", "node_modules/", "__pycache__/", "*.pyc", ".pytest_cache/", ".mypy_cache/",
            ".ruff_cache/", ".tox/", ".gradle/", "target/")

_IDENTITY = "harness"
_DATE = "2000-01-01T00:00:00+0000"
_MESSAGE = "harness writer baseline"


class WriterTreeError(Exception):
    """The local repository could not be built (a fault on our side)."""


@dataclass(frozen=True)
class WriterTree:
    path: Path             # directory to copy into the VM (contains the tree and ``.git``)
    baseline_sha: str      # the local commit; the base of every extraction


def _env(home: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0", "GIT_ATTR_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": _IDENTITY, "GIT_AUTHOR_EMAIL": f"{_IDENTITY}@localhost", "GIT_AUTHOR_DATE": _DATE,
        "GIT_COMMITTER_NAME": _IDENTITY, "GIT_COMMITTER_EMAIL": f"{_IDENTITY}@localhost", "GIT_COMMITTER_DATE": _DATE,
    }


def _git(cwd: Path, env: dict[str, str], *args: str) -> str:
    proc = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
                           "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                          cwd=cwd, env=env, capture_output=True, check=False)
    if proc.returncode != 0:
        raise WriterTreeError(f"git {args[0]} failed ({proc.returncode}): "
                              f"{proc.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return proc.stdout.decode("utf-8", "replace").strip()


@contextmanager
def writer_tree(repo: Path, base_sha: str) -> Iterator[WriterTree]:
    """Build the writer's tree in a temporary directory that is removed on exit."""
    scratch = Path(tempfile.mkdtemp(prefix="harness-writer-"))
    try:
        os.chmod(scratch, 0o700)
        tree = scratch / "work"
        tree.mkdir(mode=0o700)
        home = scratch / "home"
        home.mkdir(mode=0o700)
        template = scratch / "template"           # an empty template dir: no sample hooks, no host config
        template.mkdir(mode=0o700)
        materialize_commit(Path(repo), base_sha, tree)
        env = _env(home)
        _git(tree, env, "init", "-q", f"--template={template}")
        exclude = tree / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("\n".join(EXCLUDES) + "\n")
        _git(tree, env, "add", "-A")
        _git(tree, env, "commit", "-q", "--no-verify", "--allow-empty", "-m", _MESSAGE)
        sha = _git(tree, env, "rev-parse", "HEAD")
        yield WriterTree(tree, sha)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
