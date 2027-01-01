"""The recipe: read the setup script from the base commit, digest it, and build the environment spec (spec recipe-contract).

The script is never interpreted. The harness reads its bytes with ``git`` from the base commit, stages them outside the
tree, runs them, and records a digest. One function builds the :class:`~harness.gate.prepare.PrepareSpec` from the
policy, so the baseline, the gate and the writer VM replay the same thing.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import gitutil
from .hosts import Denial, HostGate
from .gate.paths import input_match, matching_inputs, relative_to_root  # noqa: F401
from .gate.prelude import PRELUDE_VERSION
from .gate.prepare import MAX_WINDOW_FILES, VM_DIR, PrepareSpec
from .policy import Policy

MAX_SCRIPT_BYTES = 256 * 1024


class RecipeError(Exception):
    """The recipe cannot be used. Before any VM exists; the run ends ``ESCALATE(policy)``."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class HostsNotApproved(RecipeError):
    """The host catalog does not approve every host the policy needs; no window is opened (spec host-catalog).

    ``reason`` is the message (as for every :class:`RecipeError`); ``denial_reason`` is ``not-in-catalog``,
    ``no-catalog`` or ``catalog-invalid``.
    """

    def __init__(self, denial: Denial):
        self.denial = denial
        self.hosts = denial.hosts
        self.denial_reason = denial.reason
        self.catalog_path = denial.path
        self.snippet = denial.snippet
        super().__init__(denial.message())


def read_script(repo: Path, base_sha: str, path: str) -> bytes:
    """The script's bytes at ``base_sha``: a regular file of at most 256 KiB, never a symlink or submodule."""
    try:
        root = gitutil.repo_root(repo)
        entry = gitutil.tree_entry(root, base_sha, path)
        if entry is None:
            raise RecipeError(f"recipe.setup {path!r} does not exist at the base commit")
        if not entry.is_regular_file:
            raise RecipeError(f"recipe.setup {path!r} must be a regular file at the base commit "
                              f"(found {entry.type} mode {entry.mode})")
        size = gitutil.blob_size(root, entry.sha)
        if size > MAX_SCRIPT_BYTES:
            raise RecipeError(f"recipe.setup {path!r} is {size} bytes, over the limit of {MAX_SCRIPT_BYTES}")
        return gitutil.show_blob(root, base_sha, path)
    except gitutil.GitError as exc:
        raise RecipeError(f"cannot read recipe.setup {path!r} at the base commit: {exc}") from exc


def resolve_inputs(repo: Path, base_sha: str, policy: Policy) -> dict[str, list[str]]:
    """Regular files at the base commit that each ``window_inputs`` pattern matches (symlinks and submodules excluded)."""
    patterns = policy.recipe.window_inputs
    if not patterns:
        return {}
    try:
        items, truncated = gitutil.list_tree(gitutil.repo_root(repo), base_sha)
    except gitutil.GitError as exc:
        raise RecipeError(f"cannot list the base commit: {exc}") from exc
    files = [i.path for i in items if not i.is_symlink and not i.is_submodule]
    found: dict[str, list[str]] = {}
    for pat in patterns:
        found[pat] = matching_inputs([pat], files, policy.root)
    return found


def check_recipe(repo: Path, base_sha: str, policy: Policy) -> tuple[str, ...]:
    """Every problem the recipe has at the base commit, as messages naming the key or path."""
    errors: list[str] = []
    if policy.recipe.setup:
        try:
            read_script(repo, base_sha, policy.recipe.setup)
        except RecipeError as exc:
            errors.append(exc.reason)
    try:
        found = resolve_inputs(repo, base_sha, policy)
    except RecipeError as exc:
        errors.append(exc.reason)
        return tuple(errors)
    total = len({p for v in found.values() for p in v})
    for pat, paths in found.items():
        if len(paths) > MAX_WINDOW_FILES:
            errors.append(f"recipe.window_inputs pattern {pat!r} matches {len(paths)} files at the base commit, "
                          f"over the limit of {MAX_WINDOW_FILES}")
    if total > MAX_WINDOW_FILES and not errors:
        errors.append(f"recipe.window_inputs match {total} files at the base commit, over the limit of "
                      f"{MAX_WINDOW_FILES}")
    return tuple(errors)


def recipe_digest(policy: Policy, script: bytes | None) -> str:
    """SHA-256 of the canonical document: effective setup step, window inputs, fingerprint commands, prelude version.

    ``notes`` is left out: it explains the recipe and changes nothing it does.
    """
    if script is not None:
        step: dict | None = {"script": hashlib.sha256(script).hexdigest()}
    elif policy.install:
        step = {"install": policy.install}
    else:
        step = None
    doc = {"setup": step, "window_inputs": list(policy.recipe.window_inputs),
           "fingerprint": list(policy.recipe.fingerprint), "prelude": PRELUDE_VERSION}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def build_spec(policy: Policy, repo: Path, base_sha: str, *, hosts: HostGate, vm_dir: str = VM_DIR) -> PrepareSpec:
    """The environment spec for every VM of a run, built in one place from ``(policy, repo, base_sha)``.

    Raises :class:`RecipeError` when the script or the declared inputs cannot be used, and
    :class:`HostsNotApproved` when a window would open for a host the catalog does not approve. Nothing has been
    created at that point, so no window can open.
    """
    script = read_script(repo, base_sha, policy.recipe.setup) if policy.recipe.setup else None
    digest = recipe_digest(policy, script)
    if policy.network_registries and (policy.install or script is not None):
        denial = hosts.check(policy.network_registries, digest)
        if denial is not None:
            raise HostsNotApproved(denial)
    errors = check_recipe(repo, base_sha, policy) if policy.recipe.window_inputs else ()
    if errors:
        raise RecipeError(errors[0])
    return PrepareSpec(install=policy.install, root=policy.root, registries=policy.network_registries,
                       vm_dir=vm_dir, script=script, script_path=policy.recipe.setup,
                       window_inputs=policy.recipe.window_inputs, fingerprint=policy.recipe.fingerprint,
                       digest=digest, hosts_checked=True)

