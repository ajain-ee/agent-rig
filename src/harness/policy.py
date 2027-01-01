"""Policy loading from the base commit (design D1 to D4, D8).

``.harness.yaml`` is read with ``git show <base>:.harness.yaml``. The working
tree is never used as a source of policy. The whole PRD §8 schema is validated
and unknown keys are rejected. S5 acts on ``checks``, ``may_change``, ``install``,
``root``, ``network.registries``, ``protected`` and ``generated``; the other keys are
validated and preserved for later stories.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from fnmatch import fnmatchcase
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Mapping

import yaml
from yaml.events import AliasEvent

from . import gitutil
from .gate.paths import DEFAULT_PROTECTED, path_match
from .verdict.types import HARD_MAX_RUNS, CheckSpec, Stability

POLICY_PATH = ".harness.yaml"
MAX_POLICY_BYTES = 1024 * 1024

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_SANDBOXES = ("sbx", "openshell", "k8s")
_PATH_NAMES = ("quick", "standard", "large")


class Source(str, Enum):
    DECLARED = "declared"
    INFERRED = "inferred"


@dataclass(frozen=True)
class PolicyCheck:
    """A check to run: the S2 ``CheckSpec`` plus the commands (design D4)."""

    spec: CheckSpec
    run: str
    run_subset: str | None = None
    source: Source = Source.DECLARED

    @property
    def id(self) -> str:
        return self.spec.id


@dataclass(frozen=True)
class PathPolicy:
    budget_usd: float | None = None
    retries: int | None = None
    model: str | None = None
    verifier: str | None = None
    verifier_model: str | None = None


@dataclass(frozen=True)
class Sensors:
    diff_cover_min: float | None = None
    mutation: str | None = None
    semgrep: str | None = None


RECIPE_MAX_FINGERPRINTS = 8
RECIPE_MAX_NOTES = 2000


@dataclass(frozen=True)
class Recipe:
    """The ``recipe:`` declaration (spec recipe-contract): a setup script and the facts around it."""

    setup: str | None = None
    window_inputs: tuple[str, ...] = ()
    fingerprint: tuple[str, ...] = ()
    notes: str | None = None


@dataclass(frozen=True)
class Policy:
    source: Source
    sha256: str
    checks: tuple[PolicyCheck, ...] = ()
    sandbox: str | None = None
    network_registries: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()
    generated: tuple[str, ...] = ()
    may_change: tuple[str, ...] = ()
    paths: Mapping[str, PathPolicy] = field(default_factory=lambda: MappingProxyType({}))
    sensors: Sensors = Sensors()
    install: str | None = None
    root: str = "."
    recipe: Recipe = Recipe()

    @property
    def setup_step(self) -> str | None:
        """The effective setup: the ``install`` command, or the ``recipe.setup`` script path."""
        return self.install or self.recipe.setup


@dataclass(frozen=True)
class PolicyLoad:
    """Result of looking for a declared policy at the base commit."""

    kind: Literal["absent", "declared", "invalid"]
    policy: Policy | None = None
    errors: tuple[str, ...] = ()
    notice: str | None = None


# --------------------------------------------------------------------------
# Safe YAML loading (design D2)


class PolicyYAMLError(Exception):
    pass


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys, anchors, aliases and explicit tags."""

    def compose_node(self, parent, index):  # type: ignore[override]
        event = self.peek_event()
        if isinstance(event, AliasEvent):
            raise PolicyYAMLError(f"line {event.start_mark.line + 1}: aliases are not allowed")
        if getattr(event, "anchor", None) is not None:
            raise PolicyYAMLError(f"line {event.start_mark.line + 1}: anchors are not allowed")
        if getattr(event, "tag", None) is not None:
            raise PolicyYAMLError(f"line {event.start_mark.line + 1}: explicit tags are not allowed")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):  # type: ignore[override]
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if not isinstance(key, str):
                raise PolicyYAMLError(
                    f"line {key_node.start_mark.line + 1}: mapping keys must be strings, got {key!r}"
                )
            if key in seen:
                raise PolicyYAMLError(f"line {key_node.start_mark.line + 1}: duplicate key {key!r}")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def parse_yaml(data: bytes) -> Any:
    """Parse policy bytes. Raises ``PolicyYAMLError`` on any problem."""
    if len(data) > MAX_POLICY_BYTES:
        raise PolicyYAMLError(f"policy larger than {MAX_POLICY_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PolicyYAMLError(f"not valid UTF-8: {exc}") from exc
    try:
        loader = _StrictLoader(text)
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()
    except PolicyYAMLError:
        raise
    except yaml.YAMLError as exc:
        raise PolicyYAMLError(f"invalid YAML: {str(exc).splitlines()[0] if str(exc) else exc}") from exc
    except RecursionError as exc:
        raise PolicyYAMLError("YAML nested too deeply") from exc


# --------------------------------------------------------------------------
# Schema validation (design D2, D3)


class _Errors:
    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, path: str, msg: str) -> None:
        self.items.append(f"{path}: {msg}" if path else msg)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _unknown(m: Mapping[str, Any], allowed: tuple[str, ...], path: str, errs: _Errors) -> None:
    for key in m:
        if key not in allowed:
            errs.add(f"{path}.{key}" if path else key, "unknown key")


def _str_list(v: Any, path: str, errs: _Errors) -> tuple[str, ...]:
    if not isinstance(v, list):
        errs.add(path, f"expected a list of strings, got {type(v).__name__}")
        return ()
    out: list[str] = []
    for i, item in enumerate(v):
        if isinstance(item, str) and item:
            out.append(item)
        else:
            errs.add(f"{path}[{i}]", "expected a non-empty string")
    return tuple(out)


def _opt_str(m: Mapping[str, Any], key: str, path: str, errs: _Errors) -> str | None:
    if key not in m:
        return None
    v = m[key]
    if isinstance(v, str) and v:
        return v
    errs.add(f"{path}.{key}" if path else key, "expected a non-empty string")
    return None


_HOST_RE = re.compile(r"^[A-Za-z0-9*][A-Za-z0-9.*-]*(:[0-9]{1,5})?$")


def _registries(v: Any, errs: _Errors) -> tuple[str, ...]:
    """Hosts go to ``sbx policy allow network``: refuse anything that is not a plain host[:port]."""
    out = _str_list(v, "network.registries", errs)
    good: list[str] = []
    for i, host in enumerate(out):
        if _HOST_RE.fullmatch(host):
            good.append(host)
        else:
            errs.add(f"network.registries[{i}]", "expected a host name, optionally with :port")
    return tuple(good)


def _root(data: Mapping[str, Any], errs: _Errors) -> str:
    if "root" not in data:
        return "."
    v = data["root"]
    if not isinstance(v, str) or not v:
        errs.add("root", "expected a non-empty relative path")
        return "."
    norm = posixpath.normpath(v)
    if v.startswith("/") or "\\" in v or "\x00" in v or norm == ".." or norm.startswith("../"):
        errs.add("root", "must be a relative path inside the repo (no '..', no absolute path)")
        return "."
    return norm


def _install(data: Mapping[str, Any], errs: _Errors) -> str | None:
    if "install" not in data:
        return None
    v = data["install"]
    if isinstance(v, str) and v.strip():
        return v
    errs.add("install", "expected a non-empty command string")
    return None


def _relative_path(v: str) -> bool:
    parts = v.split("/")
    return not (v.startswith("/") or "\\" in v or "\x00" in v or ".." in parts)


def _recipe(data: Mapping[str, Any], errs: _Errors) -> Recipe:
    if "recipe" not in data:
        return Recipe()
    raw = data["recipe"]
    if not isinstance(raw, dict):
        errs.add("recipe", f"expected a mapping, got {type(raw).__name__}")
        return Recipe()
    _unknown(raw, ("setup", "window_inputs", "fingerprint", "notes"), "recipe", errs)
    setup = None
    if "setup" in raw:
        v = raw["setup"]
        if not isinstance(v, str) or not v.strip():
            errs.add("recipe.setup", "expected a non-empty relative file path")
        elif not _relative_path(v) or v.endswith("/") or posixpath.normpath(v) in (".", ".."):
            errs.add("recipe.setup", "must be a relative file path inside the repo (no '..', no absolute path, "
                                     "no backslash)")
        else:
            setup = posixpath.normpath(v)
    inputs: tuple[str, ...] = ()
    if "window_inputs" in raw:
        inputs = _str_list(raw["window_inputs"], "recipe.window_inputs", errs)
        for i, pat in enumerate(inputs):
            if not _relative_path(pat):
                errs.add(f"recipe.window_inputs[{i}]", f"pattern {pat!r} must be relative to the project root "
                                                       "(no '..', no absolute path, no backslash)")
    probes: tuple[str, ...] = ()
    if "fingerprint" in raw:
        probes = _str_list(raw["fingerprint"], "recipe.fingerprint", errs)
        if len(probes) > RECIPE_MAX_FINGERPRINTS:
            errs.add("recipe.fingerprint", f"{len(probes)} commands, over the limit of {RECIPE_MAX_FINGERPRINTS}")
    notes = None
    if "notes" in raw:
        v = raw["notes"]
        if not isinstance(v, str):
            errs.add("recipe.notes", "expected a string")
        elif len(v) > RECIPE_MAX_NOTES:
            errs.add("recipe.notes", f"{len(v)} characters, over the limit of {RECIPE_MAX_NOTES}")
        else:
            notes = v
    return Recipe(setup, inputs, probes, notes)


def _opt_onoff(m: Mapping[str, Any], key: str, path: str, errs: _Errors) -> str | None:
    """YAML 1.1 reads ``off``/``on`` as booleans; normalise them back to words."""
    if key not in m:
        return None
    v = m[key]
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, str) and v:
        return v
    errs.add(f"{path}.{key}", "expected a non-empty string")
    return None


def _report_name(m: Mapping[str, Any], key: str, path: str, errs: _Errors) -> str | None:
    name = _opt_str(m, key, path, errs)
    if name is None:
        return None
    if "/" in name or "\\" in name or name in (".", "..") or "\x00" in name:
        errs.add(f"{path}.{key}", "must be a plain file name (no path separators)")
        return None
    return name


_GLOB_CHARS = set("*?[")


def _hits_protected(pattern: str, protected: tuple[str, ...]) -> bool:
    """True when a report pattern could match a protected path. Conservative: checks the pattern text as a path,
    and every literal protected file or directory against the pattern."""
    for prot in (*DEFAULT_PROTECTED, *protected):
        if path_match(prot, pattern):
            return True
        literal = prot.rstrip("/")
        if literal and not (_GLOB_CHARS & set(literal)):
            if prot.endswith("/"):
                if pattern.startswith(literal + "/") or ("/" + literal + "/") in pattern:
                    return True
            elif fnmatchcase(literal, pattern) or fnmatchcase(pattern.rsplit("/", 1)[-1], literal):
                return True
    return False


def _report_spec(m: Mapping[str, Any], path: str, protected: tuple[str, ...], errs: _Errors,
                 check_id: str | None) -> str | tuple[str, ...] | None:
    """``reports.junit``: a plain file name in the output directory, or root-relative glob patterns."""
    if "junit" not in m:
        return None
    v = m["junit"]
    if not isinstance(v, list):
        return _report_name(m, "junit", path, errs)
    where = f"{path}.junit"
    if not v:
        errs.add(where, "expected at least one pattern")
        return None
    out: list[str] = []
    for i, pat in enumerate(v):
        name = f"{where}[{i}]"
        label = f"check {check_id!r} pattern {pat!r}" if check_id else f"pattern {pat!r}"
        if not isinstance(pat, str) or not pat.strip():
            errs.add(name, "expected a non-empty string")
            continue
        parts = pat.split("/")
        if pat.startswith("/") or "\\" in pat or "\x00" in pat or ".." in parts:
            errs.add(name, f"{label}: must be relative to the project root (no leading '/', no '..')")
        elif any(p == "" for p in parts[:-1]) or parts[-1] in ("", ".") or pat.endswith("/"):
            errs.add(name, f"{label}: must name files, not a directory")
        elif _hits_protected(pat, protected):
            errs.add(name, f"{label}: matches a protected path")
        else:
            out.append(pat)
    return tuple(out) if len(out) == len(v) else None


def _stability(raw: Any, path: str, errs: _Errors) -> Stability:
    d = Stability()
    if raw is None:
        return d
    where = f"{path}.stability"
    if not isinstance(raw, dict):
        errs.add(where, f"expected a mapping, got {type(raw).__name__}")
        return d
    _unknown(raw, ("min_runs", "max_runs", "unstable_threshold"), where, errs)
    min_runs, max_runs, thr = d.min_runs, d.max_runs, d.unstable_threshold
    if "min_runs" in raw:
        if _is_int(raw["min_runs"]) and raw["min_runs"] >= 2:
            min_runs = raw["min_runs"]
        else:
            errs.add(f"{where}.min_runs", "expected an integer of at least 2")
    if "max_runs" in raw:
        v = raw["max_runs"]
        if not _is_int(v) or v < 2:
            errs.add(f"{where}.max_runs", "expected an integer of at least 2")
        elif v > HARD_MAX_RUNS:
            errs.add(f"{where}.max_runs", f"{v} is over the cap of {HARD_MAX_RUNS}")
        else:
            max_runs = v
    if "unstable_threshold" in raw:
        v = raw["unstable_threshold"]
        if _is_num(v) and 0 <= v <= 1:
            thr = float(v)
        else:
            errs.add(f"{where}.unstable_threshold", "expected a number from 0 to 1")
    if min_runs > max_runs:
        errs.add(f"{where}.min_runs", f"min_runs ({min_runs}) is above max_runs ({max_runs})")
    return Stability(min_runs, max_runs, thr)


def _dedupe(*groups: tuple[str, ...]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for g in groups:
        for item in g:
            seen.setdefault(item, None)
    return tuple(seen)


def _validate_check(
    raw: Any, idx: int, repo_may_change: tuple[str, ...], task_may_change: tuple[str, ...], errs: _Errors,
    protected: tuple[str, ...] = (),
) -> PolicyCheck | None:
    path = f"checks[{idx}]"
    if not isinstance(raw, dict):
        errs.add(path, f"expected a mapping, got {type(raw).__name__}")
        return None
    _unknown(raw, ("id", "run", "reports", "run_subset", "tier", "may_change", "stability"), path, errs)

    cid = None
    if "id" not in raw:
        errs.add(path, "missing required key 'id'")
    elif not isinstance(raw["id"], str) or not _ID_RE.match(raw["id"]):
        errs.add(f"{path}.id", "expected letters, digits, '_', '.' or '-' (starting with a letter or digit)")
    else:
        cid = raw["id"]

    run = None
    if "run" not in raw:
        errs.add(path, "missing required key 'run'")
    else:
        run = _opt_str(raw, "run", path, errs)

    junit = coverage = None
    if "reports" in raw:
        rep = raw["reports"]
        if not isinstance(rep, dict):
            errs.add(f"{path}.reports", f"expected a mapping, got {type(rep).__name__}")
        else:
            _unknown(rep, ("junit", "coverage"), f"{path}.reports", errs)
            junit = _report_spec(rep, f"{path}.reports", protected, errs, cid)
            coverage = _report_name(rep, "coverage", f"{path}.reports", errs)

    run_subset = _opt_str(raw, "run_subset", path, errs)
    stability = _stability(raw.get("stability"), path, errs)

    tier = 0
    if "tier" in raw:
        if _is_int(raw["tier"]) and raw["tier"] >= 0:
            tier = raw["tier"]
        else:
            errs.add(f"{path}.tier", "expected a non-negative integer")

    check_mc: tuple[str, ...] = ()
    if "may_change" in raw:
        check_mc = _str_list(raw["may_change"], f"{path}.may_change", errs)

    if cid is None or run is None:
        return None
    spec = CheckSpec(
        id=cid,
        junit=junit,
        coverage=coverage,
        has_run_subset=run_subset is not None,
        may_change=_dedupe(repo_may_change, task_may_change, check_mc),
        tier=tier,
        hidden=False,
        stability=stability,
    )
    return PolicyCheck(spec=spec, run=run, run_subset=run_subset, source=Source.DECLARED)


def validate_policy(
    data: Any, sha256: str, task_may_change: tuple[str, ...] = ()
) -> tuple[Policy | None, tuple[str, ...]]:
    """Validate parsed YAML. Returns ``(policy, errors)``; policy is None if errors."""
    errs = _Errors()
    if data is None:
        data = {}
    if not isinstance(data, dict):
        errs.add("", f"top level must be a mapping, got {type(data).__name__}")
        return None, tuple(errs.items)

    _unknown(data, ("sandbox", "checks", "network", "protected", "generated", "may_change",
                    "paths", "sensors", "install", "root", "recipe"), "", errs)
    install = _install(data, errs)
    recipe = _recipe(data, errs)
    if install and recipe.setup:
        errs.add("install", "cannot be combined with recipe.setup: declare one setup step")
    root = _root(data, errs)

    sandbox = _opt_str(data, "sandbox", "", errs)
    if sandbox is not None and sandbox not in _SANDBOXES:
        errs.add("sandbox", f"expected one of {', '.join(_SANDBOXES)}")
        sandbox = None

    protected = _str_list(data["protected"], "protected", errs) if "protected" in data else ()
    generated = _str_list(data["generated"], "generated", errs) if "generated" in data else ()
    repo_mc = _str_list(data["may_change"], "may_change", errs) if "may_change" in data else ()

    registries: tuple[str, ...] = ()
    if "network" in data:
        net = data["network"]
        if not isinstance(net, dict):
            errs.add("network", f"expected a mapping, got {type(net).__name__}")
        else:
            _unknown(net, ("registries",), "network", errs)
            if "registries" in net:
                registries = _registries(net["registries"], errs)

    paths: dict[str, PathPolicy] = {}
    if "paths" in data:
        raw_paths = data["paths"]
        if not isinstance(raw_paths, dict):
            errs.add("paths", f"expected a mapping, got {type(raw_paths).__name__}")
        else:
            _unknown(raw_paths, _PATH_NAMES, "paths", errs)
            for name in _PATH_NAMES:
                if name not in raw_paths:
                    continue
                p = raw_paths[name]
                pp = f"paths.{name}"
                if not isinstance(p, dict):
                    errs.add(pp, f"expected a mapping, got {type(p).__name__}")
                    continue
                _unknown(p, ("budget_usd", "retries", "model", "verifier", "verifier_model"), pp, errs)
                budget = retries = None
                if "budget_usd" in p:
                    if _is_num(p["budget_usd"]) and p["budget_usd"] >= 0:
                        budget = float(p["budget_usd"])
                    else:
                        errs.add(f"{pp}.budget_usd", "expected a non-negative number")
                if "retries" in p:
                    if _is_int(p["retries"]) and p["retries"] >= 0:
                        retries = p["retries"]
                    else:
                        errs.add(f"{pp}.retries", "expected a non-negative integer")
                paths[name] = PathPolicy(
                    budget_usd=budget,
                    retries=retries,
                    model=_opt_str(p, "model", pp, errs),
                    verifier=_opt_str(p, "verifier", pp, errs),
                    verifier_model=_opt_str(p, "verifier_model", pp, errs),
                )

    sensors = Sensors()
    if "sensors" in data:
        s = data["sensors"]
        if not isinstance(s, dict):
            errs.add("sensors", f"expected a mapping, got {type(s).__name__}")
        else:
            _unknown(s, ("diff_cover_min", "mutation", "semgrep"), "sensors", errs)
            dcm = None
            if "diff_cover_min" in s:
                if _is_num(s["diff_cover_min"]) and 0 <= s["diff_cover_min"] <= 100:
                    dcm = float(s["diff_cover_min"])
                else:
                    errs.add("sensors.diff_cover_min", "expected a number from 0 to 100")
            sensors = Sensors(
                diff_cover_min=dcm,
                mutation=_opt_onoff(s, "mutation", "sensors", errs),
                semgrep=_opt_onoff(s, "semgrep", "sensors", errs),
            )

    checks: list[PolicyCheck] = []
    if "checks" in data:
        raw_checks = data["checks"]
        if not isinstance(raw_checks, list):
            errs.add("checks", f"expected a list, got {type(raw_checks).__name__}")
        else:
            seen: set[str] = set()
            for i, raw in enumerate(raw_checks):
                pc = _validate_check(raw, i, repo_mc, task_may_change, errs, protected)
                if pc is None:
                    continue
                if pc.id in seen:
                    errs.add(f"checks[{i}].id", f"duplicate check id {pc.id!r}")
                    continue
                seen.add(pc.id)
                checks.append(pc)

    if errs.items:
        return None, tuple(errs.items)
    if recipe.setup:        # a may_change pattern cannot unprotect it: intake treats it as locked
        protected = _dedupe(protected, (recipe.setup,))
    return (
        Policy(
            source=Source.DECLARED,
            sha256=sha256,
            checks=tuple(checks),
            sandbox=sandbox,
            network_registries=registries,
            protected=protected,
            generated=generated,
            may_change=repo_mc,
            paths=MappingProxyType(paths),
            sensors=sensors,
            install=install,
            root=root,
            recipe=recipe,
        ),
        (),
    )


# --------------------------------------------------------------------------
# Loading from the base commit (design D1, D7, D8)


def policy_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _working_tree_notice(repo_root: Path, base_bytes: bytes | None) -> str | None:
    """Return a notice if the working-tree file differs from the base bytes.

    The file is compared, never used as policy. A symlink counts as different
    and is not followed.
    """
    wt = repo_root / POLICY_PATH
    if wt.is_symlink():
        differs = True
    elif wt.is_file():
        try:
            differs = wt.read_bytes() != base_bytes
        except OSError:
            differs = True
    else:
        differs = base_bytes is not None  # present at base, removed in working tree
    if not differs:
        return None
    return f"working-tree {POLICY_PATH} differs from base; using base"


def load_policy(
    repo: Path, base_sha: str, task_may_change: tuple[str, ...] = ()
) -> PolicyLoad:
    """Look for ``.harness.yaml`` at ``base_sha`` and validate it.

    Returns kind ``absent`` when the base has no policy file (inference applies),
    ``invalid`` when the file exists but cannot be read or fails validation, and
    ``declared`` with a ``Policy`` otherwise.
    """
    try:
        root = gitutil.repo_root(repo)
        entry = gitutil.tree_entry(root, base_sha, POLICY_PATH)
    except gitutil.GitError as exc:
        return PolicyLoad("invalid", errors=(f"cannot read base commit: {exc}",))

    if entry is None:
        notice = _working_tree_notice(root, None)
        return PolicyLoad("absent", notice=notice)

    if not entry.is_regular_file:
        return PolicyLoad(
            "invalid",
            errors=(f"{POLICY_PATH} at base must be a regular file (found {entry.type} mode {entry.mode})",),
        )
    try:
        raw = gitutil.show_blob(root, base_sha, POLICY_PATH)
    except gitutil.GitError as exc:
        return PolicyLoad("invalid", errors=(f"cannot read {POLICY_PATH} at base: {exc}",))

    notice = _working_tree_notice(root, raw)
    digest = policy_hash(raw)
    try:
        data = parse_yaml(raw)
    except PolicyYAMLError as exc:
        return PolicyLoad("invalid", errors=(str(exc),), notice=notice)
    policy, errors = validate_policy(data, digest, tuple(task_may_change))
    if errors:
        return PolicyLoad("invalid", errors=errors, notice=notice)
    from .recipe import check_recipe          # reads the script and the declared inputs at base
    recipe_errors = check_recipe(root, base_sha, policy)
    if recipe_errors:
        return PolicyLoad("invalid", errors=recipe_errors, notice=notice)
    return PolicyLoad("declared", policy=policy, notice=notice)
