"""Infer checks from manifests at the base commit (design D5, D6).

Inferred checks are exit-code only: no reports, no ``run_subset``. All language
knowledge lives in ``INFERENCE_TABLE``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import gitutil
from .policy import Policy, PolicyCheck, Source
from .verdict.types import CheckSpec

MAX_MANIFEST_BYTES = 1024 * 1024


def _always(_: bytes) -> bool:
    return True


def _has_npm_test(data: bytes) -> bool:
    try:
        scripts = json.loads(data.decode("utf-8")).get("scripts")
    except (UnicodeDecodeError, ValueError, AttributeError):
        return False
    return isinstance(scripts, dict) and isinstance(scripts.get("test"), str)


def _has_make_test(data: bytes) -> bool:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return re.search(r"(?m)^test[ \t]*:(?!=)", text) is not None


@dataclass(frozen=True)
class InferenceRule:
    manifest: str
    check_id: str
    command: str
    applies: Callable[[bytes], bool]
    lockfile: str | None = None       # a regular file at base that enables the install below
    install: str | None = None
    locked_command: str | None = None  # check command when the install ran (network is closed after it)
    registries: tuple[str, ...] = ()   # hosts the install needs; the window opens only for listed hosts


INFERENCE_TABLE: tuple[InferenceRule, ...] = (
    InferenceRule("pyproject.toml", "pytest", "uv run pytest -q", _always,
                  lockfile="uv.lock", install="uv sync --frozen",
                  locked_command="uv run --no-sync pytest -q",
                  registries=("pypi.org", "files.pythonhosted.org")),
    InferenceRule("package.json", "npm-test", "npm test", _has_npm_test),
    InferenceRule("go.mod", "go-test", "go test ./...", _always),
    InferenceRule("Makefile", "make-test", "make test", _has_make_test),
    InferenceRule("pom.xml", "mvn-test", "mvn -q test", _always),
)


def _read_manifest(repo: Path, base_sha: str, name: str) -> bytes | None:
    entry = gitutil.tree_entry(repo, base_sha, name)
    if entry is None or not entry.is_regular_file:
        return None
    data = gitutil.show_blob(repo, base_sha, name)
    return data if len(data) <= MAX_MANIFEST_BYTES else None


def _is_regular_file(repo: Path, base_sha: str, name: str) -> bool:
    entry = gitutil.tree_entry(repo, base_sha, name)
    return entry is not None and entry.is_regular_file


def infer_checks(
    repo: Path, base_sha: str, task_may_change: tuple[str, ...] = ()
) -> Policy | None:
    """Return an INFERRED ``Policy``, or None when nothing can be inferred.

    Call this only when the base commit has no ``.harness.yaml``.
    """
    root = gitutil.repo_root(repo)
    checks: list[PolicyCheck] = []
    installs: list[str] = []
    registries: list[str] = []
    for rule in INFERENCE_TABLE:
        data = _read_manifest(root, base_sha, rule.manifest)
        if data is None or not rule.applies(data):
            continue
        command = rule.command
        if rule.lockfile and rule.install and _is_regular_file(root, base_sha, rule.lockfile):
            installs.append(rule.install)
            registries.extend(rule.registries)
            command = rule.locked_command or command
        spec = CheckSpec(id=rule.check_id, may_change=tuple(dict.fromkeys(task_may_change)))
        checks.append(PolicyCheck(spec=spec, run=command, source=Source.INFERRED))
    if not checks:
        return None
    digest = hashlib.sha256(
        b"".join(f"{c.id}\t{c.run}\n".encode() for c in checks)
    ).hexdigest()
    return Policy(source=Source.INFERRED, sha256=digest, checks=tuple(checks),
                  may_change=(), install=" && ".join(installs) or None,
                  network_registries=tuple(dict.fromkeys(registries)))
