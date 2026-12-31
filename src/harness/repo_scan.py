"""Facts about a repository, read once from the base commit (design D1, D2; spec repo-scan).

``harness doctor`` turns the facts into findings and ``harness init`` turns them into a proposal, so the two
cannot disagree. Everything comes from ``HEAD`` (what a run will see), bounded and never executed. The only read
of the working tree is a status check of the few files that matter, to catch "edited but not committed".
File contents are untrusted text: nothing here runs, and anything printed goes through :func:`printable`.
"""

from __future__ import annotations

import re
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import gitutil, policy as policy_mod
from .inference import INFERENCE_TABLE, infer_checks

MAX_TREE_ENTRIES = 200_000
MAX_FILE_BYTES = 1024 * 1024
MAX_READS = 50
MAX_LISTED = 20                      # symlinks, submodules and sources named in full; the rest are counted
IGNORED_DIRS = frozenset({"node_modules", "venv", "env", "__pycache__", "vendor", "dist", "build", "target",
                          "site-packages"})
DOCKER_FILES = frozenset({"Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"})
_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_USERINFO_RE = re.compile(r"(?<=//)[^/@\s]+@")


def printable(text: object, limit: int = 200) -> str:
    """Repository text made safe to print: control characters and undecodable bytes become ``?``."""
    out = "".join("?" if unicodedata.category(c)[0] == "C" else c for c in str(text))
    return out if len(out) <= limit else out[:limit] + "..."


def _redact(url: str) -> str:
    """Drop ``user:token@`` from a URL so a credential in a lock file is never printed."""
    return _USERINFO_RE.sub("", url)


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class RepoFacts:
    error: str | None = None                 # not a repository, or no commit
    base_sha: str | None = None
    root: Path | None = None
    policy: policy_mod.PolicyLoad | None = None
    inferred: policy_mod.Policy | None = None          # only when the policy is absent
    base_dir: str = "."                      # where manifests were looked for (the declared policy's root)
    manifests: tuple[str, ...] = ()          # inference-table manifests present as regular files
    has_uv_lock: bool = False
    pytest_in_lock: bool = False             # the VM installs from uv.lock, so this is what makes pytest runnable
    pytest_signs: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()            # "name: git <url>" / "name: path <p>" from pyproject and uv.lock
    submodules: tuple[str, ...] = ()
    symlinks: tuple[str, ...] = ()
    has_agents_md: bool = False
    docker_signs: tuple[str, ...] = ()
    top_dirs: tuple[tuple[str, int], ...] = ()
    uncommitted: tuple[tuple[str, str], ...] = ()      # (status, path) of files that matter
    notes: tuple[str, ...] = ()              # skips and truncations
    tree_truncated: bool = False
    extra_counts: dict = field(default_factory=dict)   # counts behind the capped lists: symlinks, submodules, sources

    @property
    def has_commit(self) -> bool:
        return self.error is None

    @property
    def effective_policy(self) -> policy_mod.Policy | None:
        if self.policy is not None and self.policy.kind == "declared":
            return self.policy.policy
        return self.inferred


class _Reader:
    """Reads blobs of the base commit within the bounds, and records what it skipped."""

    def __init__(self, root: Path, items: dict[str, gitutil.TreeItem]):
        self.root, self.items = root, items
        self.reads = 0
        self.notes: list[str] = []

    def read(self, path: str) -> bytes | None:
        item = self.items.get(path)
        if item is None or item.type != "blob" or item.mode not in ("100644", "100755"):
            return None
        if self.reads >= MAX_READS:
            self.notes.append(f"{printable(path)} not read: the limit of {MAX_READS} files was reached")
            return None
        self.reads += 1
        try:
            if gitutil.blob_size(self.root, item.sha) > MAX_FILE_BYTES:
                self.notes.append(f"{printable(path)} not read: larger than {MAX_FILE_BYTES // 1024} KiB")
                return None
            return gitutil.cat_blob(self.root, item.sha)
        except gitutil.GitError as exc:
            self.notes.append(f"{printable(path)} not read: {printable(exc)}")
            return None


def _join(base_dir: str, name: str) -> str:
    return name if base_dir in ("", ".") else f"{base_dir.strip('/')}/{name}"


def _requirement_names(items) -> list[str]:
    names = []
    for item in items or []:
        if isinstance(item, str) and (m := _NAME_RE.match(item)):
            names.append(_norm(m.group(1)))
    return names


def _pyproject(data: bytes) -> tuple[dict | None, str | None]:
    try:
        return tomllib.loads(data.decode("utf-8")), None
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return None, f"pyproject.toml could not be parsed ({printable(exc, 80)})"


def _pyproject_facts(doc: dict) -> tuple[set[str], list[str], list[str]]:
    """Dependency names, source descriptions, and pytest signs from a parsed ``pyproject.toml``."""
    names: set[str] = set()
    project = doc.get("project") or {}
    requirements = list(project.get("dependencies") or [])
    for group in (project.get("optional-dependencies") or {}).values():
        requirements += list(group or [])
    for group in (doc.get("dependency-groups") or {}).values():
        requirements += [g for g in (group or []) if isinstance(g, str)]
    tool = doc.get("tool") or {}
    uv = tool.get("uv") or {}
    requirements += list(uv.get("dev-dependencies") or [])
    names.update(_requirement_names(requirements))
    poetry = tool.get("poetry") or {}
    names.update(_norm(k) for k in (poetry.get("dependencies") or {}))
    for grp in (poetry.get("group") or {}).values():
        names.update(_norm(k) for k in ((grp or {}).get("dependencies") or {}))
    sources: list[str] = []
    for name, spec in (uv.get("sources") or {}).items():
        if isinstance(spec, dict) and "git" in spec:
            sources.append(f"{printable(name, 60)}: git {printable(_redact(str(spec['git'])), 120)}")
        elif isinstance(spec, dict) and "path" in spec:
            sources.append(f"{printable(name, 60)}: path {printable(spec['path'], 120)}")
    for req in requirements:
        if isinstance(req, str) and "@" in req and "git+" in req:
            name, _, url = req.partition("@")
            sources.append(f"{printable(name.strip(), 60)}: git {printable(_redact(url.strip().removeprefix('git+')), 120)}")
    signs = []
    if "pytest" in (tool or {}):
        signs.append("[tool.pytest] in pyproject.toml")
    if "pytest" in names:
        signs.append("pytest in the pyproject dependencies")
    return names, sources, signs


def _lock_facts(data: bytes) -> tuple[bool, list[str], bool, str | None]:
    """``(pytest in lock, git sources, testcontainers in lock, parse problem)`` from ``uv.lock``."""
    try:
        doc = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return False, [], False, f"uv.lock could not be parsed ({printable(exc, 80)})"
    pytest, tc, sources = False, False, []
    for pkg in doc.get("package") or []:
        if not isinstance(pkg, dict):
            continue
        name = _norm(str(pkg.get("name", "")))
        pytest |= name == "pytest"
        tc |= name == "testcontainers"
        source = pkg.get("source")
        if isinstance(source, dict) and "git" in source:
            sources.append(f"{printable(name, 60)}: git {printable(_redact(str(source['git'])), 120)}")
    return pytest, sources, tc, None


def scan(repo: Path) -> RepoFacts:
    """Read the facts from the repository's ``HEAD``. Never raises for a missing repository or commit."""
    try:
        root = gitutil.repo_root(Path(repo))
        base = gitutil.head_sha(root)
    except gitutil.GitError as exc:
        return RepoFacts(error=printable(exc, 300))
    notes: list[str] = []
    try:
        listing, truncated = gitutil.list_tree(root, base, MAX_TREE_ENTRIES)
    except gitutil.GitError as exc:
        return RepoFacts(error=printable(exc, 300), base_sha=base, root=root)
    if truncated:
        notes.append(f"the tree listing stopped after {MAX_TREE_ENTRIES} entries; later paths were not looked at")
    items = {i.path: i for i in listing}
    reader = _Reader(root, items)

    load = policy_mod.load_policy(root, base)
    inferred = infer_checks(root, base) if load.kind == "absent" else None
    base_dir = "."
    if load.kind == "declared" and load.policy is not None and load.policy.root not in ("", "."):
        base_dir = load.policy.root
    at = lambda name: _join(base_dir, name)

    manifests = tuple(r.manifest for r in INFERENCE_TABLE
                      if (it := items.get(at(r.manifest))) is not None and it.type == "blob"
                      and it.mode in ("100644", "100755"))
    uv_item = items.get(at("uv.lock"))
    has_lock = uv_item is not None and uv_item.type == "blob" and uv_item.mode in ("100644", "100755")

    sources: list[str] = []
    signs: list[str] = []
    docker: list[str] = []
    pytest_locked = False
    problems: list[str] = []
    if "pyproject.toml" in manifests:
        data = reader.read(at("pyproject.toml"))
        if data is not None:
            doc, problem = _pyproject(data)
            if problem:
                problems.append(problem)
            if doc is not None:
                names, srcs, sgn = _pyproject_facts(doc)
                sources += srcs
                signs += sgn
                if "testcontainers" in names:
                    docker.append("testcontainers dependency")
    if has_lock:
        data = reader.read(at("uv.lock"))
        if data is not None:
            pytest_locked, srcs, tc, problem = _lock_facts(data)
            if problem:
                problems.append(problem)
            sources += [s for s in srcs if s not in sources]
            if pytest_locked:
                signs.append("pytest in uv.lock")
            if tc and "testcontainers dependency" not in docker:
                docker.append("testcontainers dependency")

    tests = 0
    dirs: dict[str, int] = {}
    symlinks: list[str] = []
    submodules: list[str] = []
    for path, it in items.items():
        parts = PurePosixPath(path).parts
        base_name = parts[-1]
        if it.is_symlink:
            symlinks.append(path)
        if it.is_submodule:
            submodules.append(path)
        if base_name == "conftest.py" and "conftest.py" not in signs:
            signs.append("conftest.py")
        if base_name == "pytest.ini" and "pytest.ini" not in signs:
            signs.append("pytest.ini")
        if base_name.endswith(".py") and (base_name.startswith("test_") or base_name.endswith("_test.py")):
            tests += 1
        if base_name in DOCKER_FILES and base_name not in docker:
            docker.append(base_name)
        if len(parts) > 1 and not parts[0].startswith(".") and parts[0] not in IGNORED_DIRS:
            dirs[parts[0]] = dirs.get(parts[0], 0) + 1
    if tests:
        signs.append(f"{tests} test file{'s' if tests != 1 else ''}")
    if items.get(".gitmodules") is not None and not submodules:
        submodules.append(".gitmodules")           # declared, but no commit entry (a stale file)

    watch = [".harness.yaml", "AGENTS.md", at("uv.lock"), *(at(r.manifest) for r in INFERENCE_TABLE)]
    try:
        uncommitted = tuple((s, printable(p)) for s, p in gitutil.status_paths(root, list(dict.fromkeys(watch))))
    except gitutil.GitError as exc:
        uncommitted = ()
        notes.append(f"could not check for uncommitted edits: {printable(exc)}")

    agents = items.get("AGENTS.md")
    cap = lambda seq: tuple(printable(x) for x in seq[:MAX_LISTED])
    return RepoFacts(
        base_sha=base, root=root, policy=load, inferred=inferred, base_dir=base_dir, manifests=manifests,
        has_uv_lock=has_lock, pytest_in_lock=pytest_locked, pytest_signs=tuple(dict.fromkeys(signs)),
        sources=cap(sources), submodules=cap(sorted(submodules)), symlinks=cap(sorted(symlinks)),
        has_agents_md=agents is not None and agents.type == "blob" and agents.mode in ("100644", "100755"),
        docker_signs=tuple(dict.fromkeys(docker)),
        top_dirs=tuple(sorted((printable(d, 80), n) for d, n in dirs.items()))[:30],
        uncommitted=uncommitted, notes=tuple([*notes, *reader.notes, *problems]), tree_truncated=truncated,
        extra_counts={"sources": len(sources), "submodules": len(submodules), "symlinks": len(symlinks),
                      "dirs": len(dirs)},
    )
