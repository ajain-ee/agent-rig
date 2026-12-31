"""Path matching and the default protected and lockfile lists (design D11, D12).

Patterns are gitignore-like, kept small on purpose:
- ``dir/`` matches that directory (anywhere if it has no other slash, else from the root);
- a pattern with no slash matches any path component (``conftest.py``, ``*.pth``);
- otherwise it is anchored at the repo root and matched with ``fnmatchcase``, where ``*``
  also crosses ``/`` (the same rule S2 uses for ``may_change``).
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Iterable

# PRD §12. Whole-file restore only; partial protection (package.json scripts) is out of scope.
DEFAULT_PROTECTED: tuple[str, ...] = (
    ".harness.yaml", ".claude/", ".gitmodules",
    ".github/workflows/", ".gitlab-ci.yml", ".circleci/", ".buildkite/", "Jenkinsfile",
    "azure-pipelines.yml",
    "pytest.ini", "conftest.py", "jest.config.*", "vitest.config.*",
    "sitecustomize.py", "usercustomize.py", "*.pth",
    "Makefile", "build.gradle", "pom.xml",
    "vendor/",
)

LOCKFILES: frozenset[str] = frozenset({
    "uv.lock", "poetry.lock", "Pipfile.lock", "package-lock.json", "yarn.lock",
    "pnpm-lock.yaml", "Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock",
})


def path_match(pattern: str, path: str) -> bool:
    dir_only = pattern.endswith("/")
    pat = pattern.rstrip("/")
    if not pat:
        return False
    parts = path.split("/")
    if "/" not in pat:
        scope = parts[:-1] if dir_only else parts
        return any(fnmatchcase(p, pat) for p in scope)
    pat = pat.lstrip("/")
    return fnmatchcase(path, pat) or fnmatchcase(path, pat + "/*")


def matches_any(patterns: Iterable[str], path: str) -> bool:
    return any(path_match(p, path) for p in patterns)


def is_lockfile(path: str) -> bool:
    return path.rsplit("/", 1)[-1] in LOCKFILES
