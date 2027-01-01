"""Prepare a verifier VM: copy the tree in, run the setup step in a network window, close it (design D1, D2, D4, D6, D13).

Order is fixed and verified, because the window is the only time a VM can reach the network:

    copy (declared window inputs only, or the whole tree) -> stage the script outside the tree
        -> prelude (wait for the boot-time package index update, own the tree) -> open window -> setup step
        -> (always) revoke -> restart -> probe closed -> rest of the tree -> hidden files -> fingerprint probes

Removing a rule does not close an open connection (Spike 1), so the VM is restarted; the probe afterwards is a
health check against honest failure, not a trust decision. Nothing confidential and none of the rest of the tree
enters the VM before the window is confirmed closed.
"""

from __future__ import annotations

import posixpath
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence

from ..sandbox.base import ExecResult, SandboxAdapter, SandboxError, SandboxHandle
from ..verdict.types import FeedbackItem, GateResult, GateStatus, RunState
from .intake import Change
from .paths import is_lockfile, matching_inputs
from .prelude import PRELUDE_VERSION, run_prelude

VM_DIR = "/work"
RECIPE_DIR = "/home/agent/.harness-recipe"     # outside the tree; the exec user's home (spike S12, 1.3)
INSTALL_TIMEOUT = 1800.0
INSTALL_KILL_GRACE = 15.0
TAIL_CHARS = 2000
INSTALL_KEY = "install:failed"
MAX_WINDOW_FILES = 2000
PROBE_TIMEOUT = 30.0
PROBE_KILL_GRACE = 5.0
PROBE_OUTPUT_CAP = 2048
_RUN_SCRIPT = 'chmod u+x "$1" && exec "$1"'


class NetworkNotClosed(SandboxError):
    """A window host is still reachable after revoke and restart (maps to ESCALATE(infra))."""


class WindowNotAuthorised(SandboxError):
    """A window was asked for by a spec that was not checked against the host catalog (spec host-catalog)."""


class WindowInputsTooBroad(SandboxError):
    """The declared window inputs match too many files in the tree being copied."""


@dataclass(frozen=True)
class PrepareSpec:
    install: str | None = None
    root: str = "."
    registries: tuple[str, ...] = ()
    vm_dir: str = VM_DIR
    install_timeout: float = INSTALL_TIMEOUT
    script: bytes | None = None              # the recipe's setup script, read from the base commit
    script_path: str | None = None
    window_inputs: tuple[str, ...] = ()
    fingerprint: tuple[str, ...] = ()
    digest: str = ""
    hosts_checked: bool = False              # set only by ``recipe.build_spec`` after the host catalog approved the hosts

    @property
    def workdir(self) -> str:
        return self.vm_dir if self.root in ("", ".") else posixpath.join(self.vm_dir, self.root)

    @property
    def has_setup(self) -> bool:
        return bool(self.install) or self.script is not None


@dataclass(frozen=True)
class Probe:
    command: str
    exit_code: int | None
    state: str                  # "exited" | "timed-out" | "sandbox-died" | "not-run"
    output: str = ""
    truncated: bool = False


@dataclass(frozen=True)
class Fingerprint:
    """What the environment was: the image identity, the prelude version and the probe outputs (provenance, not proof)."""

    image_identity: str | None = None
    prelude_version: int = PRELUDE_VERSION
    probes: tuple[Probe, ...] = ()

    def to_json(self) -> dict:
        return {"image_identity": self.image_identity, "prelude_version": self.prelude_version,
                "probes": [vars(p).copy() for p in self.probes]}

    @staticmethod
    def from_json(raw: dict) -> "Fingerprint":
        return Fingerprint(raw.get("image_identity"), int(raw.get("prelude_version", 0)),
                           tuple(Probe(**p) for p in raw.get("probes", [])))


@dataclass(frozen=True)
class PrepareResult:
    handle: SandboxHandle                    # use this one: the VM was restarted
    install: ExecResult | None = None        # None when no setup step ran
    blocked_hosts: tuple[str, ...] = ()      # hosts the policy log shows blocked (set on a failed install)
    fingerprint: Fingerprint = Fingerprint()
    log_mark: dict[str, int] | None = None   # blocked attempts per host once the window had closed; None if unreadable

    @property
    def install_ok(self) -> bool:
        return self.install is None or (self.install.run_state is RunState.EXITED and self.install.exit_code == 0)

    @property
    def image_identity(self) -> str | None:
        return self.fingerprint.image_identity


def prepare(adapter: SandboxAdapter, handle: SandboxHandle, tree_dir: Path, spec: PrepareSpec, *,
            hidden: Sequence[tuple[Path, str]] = (), emit=None) -> PrepareResult:
    """Make ``handle`` ready to run checks. Raises :class:`SandboxError` (infra) on adapter trouble."""
    windowed = bool(spec.has_setup and spec.registries)
    if windowed and not spec.hosts_checked:
        raise WindowNotAuthorised("the hosts of this environment spec were not checked against the host catalog, so "
                                  "no network window is opened (build the spec with recipe.build_spec)")
    _require_absent(adapter, handle, spec.vm_dir)
    identity = _identity(adapter, handle)
    staged = windowed and bool(spec.window_inputs)          # only declared inputs are in the VM while the window is open

    if staged:
        _copy_inputs(adapter, handle, Path(tree_dir), spec)
    else:
        adapter.copy_in(handle, Path(tree_dir), spec.vm_dir)
    if spec.has_setup:
        script_path = _stage_script(adapter, handle, spec)
        run_prelude(adapter, handle, spec.vm_dir, emit=emit)          # includes owning the tree
    else:
        script_path = None
        adapter.chown_tree(handle, spec.vm_dir)

    install: ExecResult | None = None
    blocked: tuple[str, ...] = ()
    if spec.has_setup:
        if windowed:
            adapter.allow_network(handle, spec.registries)
        try:
            install = adapter.exec(handle, _setup_command(spec, script_path), timeout=spec.install_timeout,
                                   kill_grace=INSTALL_KILL_GRACE, workdir=spec.workdir)
        finally:
            if windowed:
                adapter.revoke_network(handle, spec.registries)
        if windowed:
            handle = adapter.restart(handle)
            for host in spec.registries:
                if adapter.reachable(handle, host):
                    raise NetworkNotClosed(f"{host} is still reachable after the install window was closed")
        if not _ok(install):
            blocked = blocked_hosts(adapter, handle)
    mark = blocked_counts(adapter, handle)

    probes: tuple[Probe, ...] = ()
    if install is None or _ok(install):
        if staged:                                       # the window is confirmed closed: the rest of the tree
            adapter.copy_in(handle, Path(tree_dir), spec.vm_dir)
            adapter.chown_tree(handle, spec.vm_dir)
        for src, dest in hidden:       # never before the window is confirmed closed
            adapter.copy_in(handle, Path(src), dest)
            adapter.chown_tree(handle, dest)
        probes = _probe(adapter, handle, spec)
    return PrepareResult(handle, install, blocked, Fingerprint(identity, PRELUDE_VERSION, probes), mark)


def _identity(adapter: SandboxAdapter, handle: SandboxHandle) -> str | None:
    try:
        return adapter.image_identity(handle)
    except SandboxError:
        return None


def _copy_inputs(adapter: SandboxAdapter, handle: SandboxHandle, tree: Path, spec: PrepareSpec) -> None:
    """Stage 1: only the regular files the declared patterns match go in while the window is open."""
    files: list[str] = []
    for f in sorted(tree.rglob("*")):
        if f.is_file() and not f.is_symlink():
            files.append(f.relative_to(tree).as_posix())
    chosen = matching_inputs(spec.window_inputs, files, spec.root)
    if len(chosen) > MAX_WINDOW_FILES:
        raise WindowInputsTooBroad(f"recipe.window_inputs match {len(chosen)} files, over the limit of "
                                   f"{MAX_WINDOW_FILES}")
    with tempfile.TemporaryDirectory(prefix="harness-inputs-") as tmp:
        stage = Path(tmp) / "inputs"
        stage.mkdir(mode=0o700)
        for rel in chosen:
            dest = stage / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(tree / rel, dest)
        adapter.copy_in(handle, stage, spec.vm_dir)


def _stage_script(adapter: SandboxAdapter, handle: SandboxHandle, spec: PrepareSpec) -> str | None:
    """Put the base commit's script outside the tree, so a candidate's copy in the tree is never what runs."""
    if spec.script is None:
        return None
    name = posixpath.basename(spec.script_path or "setup") or "setup"
    with tempfile.TemporaryDirectory(prefix="harness-recipe-") as tmp:
        src = Path(tmp) / "recipe"
        src.mkdir(mode=0o700)
        (src / name).write_bytes(spec.script)
        adapter.copy_in(handle, src, RECIPE_DIR)
    adapter.chown_tree(handle, RECIPE_DIR)
    return f"{RECIPE_DIR}/{name}"


def _setup_command(spec: PrepareSpec, script_path: str | None) -> list[str]:
    """The ``install`` string through ``sh -c``; a script directly when it starts with ``#!``, else with ``sh``."""
    if script_path is None:
        return ["sh", "-c", spec.install or ""]
    if (spec.script or b"").startswith(b"#!"):
        return ["sh", "-c", _RUN_SCRIPT, "sh", script_path]
    return ["sh", script_path]


def _probe(adapter: SandboxAdapter, handle: SandboxHandle, spec: PrepareSpec) -> tuple[Probe, ...]:
    """Fingerprint commands, after the network is closed. A failure is recorded and never fatal."""
    out: list[Probe] = []
    for command in spec.fingerprint:
        try:
            res = adapter.exec(handle, ["sh", "-c", command], timeout=PROBE_TIMEOUT, kill_grace=PROBE_KILL_GRACE,
                               workdir=spec.workdir)
        except SandboxError as exc:
            out.append(Probe(command, None, "not-run", str(exc)[:PROBE_OUTPUT_CAP]))
            continue
        text = (res.stdout_text + res.stderr_text).strip()
        cut = len(text) > PROBE_OUTPUT_CAP or res.truncated
        out.append(Probe(command, res.exit_code, res.run_state.value.replace("_", "-"), text[:PROBE_OUTPUT_CAP], cut))
    return tuple(out)


def _ok(result: ExecResult) -> bool:
    return result.run_state is RunState.EXITED and result.exit_code == 0


def _require_absent(adapter: SandboxAdapter, handle: SandboxHandle, vm_dir: str) -> None:
    """``sbx cp`` merges into an existing directory, so a deleted file would survive (Spike 1)."""
    res = adapter.exec(handle, ["sh", "-c", 'test ! -e "$1"', "sh", vm_dir], timeout=30, kill_grace=5)
    if res.run_state is not RunState.EXITED:
        raise SandboxError(f"cannot inspect {handle.name}: {res.run_state.value} {res.reason}".strip())
    if res.exit_code != 0:
        raise SandboxError(f"{vm_dir} already exists in {handle.name}; the tree must go into an empty location")


def blocked_hosts(adapter: SandboxAdapter, handle: SandboxHandle) -> tuple[str, ...]:
    """Hosts the VM tried and could not reach (without port, and without sandbox-internal aliases)."""
    try:
        entries = adapter.policy_log(handle)
    except SandboxError:
        return ()
    hosts = {e.host.rsplit(":", 1)[0] for e in entries if not e.allowed and ".docker.internal" not in e.host}
    return tuple(sorted(hosts))


def blocked_counts(adapter: SandboxAdapter, handle: SandboxHandle) -> dict[str, int] | None:
    """Blocked attempts per host (no port) in the policy log now, or None when the log cannot be read."""
    try:
        entries = adapter.policy_log(handle)
    except SandboxError:
        return None
    counts: dict[str, int] = {}
    for e in entries:
        if not e.allowed:
            host = e.host.rsplit(":", 1)[0]
            counts[host] = counts.get(host, 0) + max(e.count, 1)
    return counts


_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0"})


def blocked_since(adapter: SandboxAdapter, handle: SandboxHandle, mark: dict[str, int] | None) -> tuple[str, ...]:
    """Hosts whose blocked count grew since ``mark``, without sandbox-internal aliases and loopback."""
    if mark is None:
        return ()
    now = blocked_counts(adapter, handle)
    if now is None:
        return ()
    return tuple(sorted(h for h, n in now.items()
                        if n > mark.get(h, 0) and ".docker.internal" not in h and h not in _LOOPBACK
                        and not h.startswith("127.")))


def went_wrong(outcome) -> bool:
    """A check that failed, broke or left no report."""
    return (outcome.run_state is not RunState.EXITED or outcome.exit_code != 0 or outcome.report_missing
            or outcome.report_error is not None)


def blocked_note(check_id: str, hosts: Sequence[str]) -> str:
    return (f"check {check_id} tried to reach: {', '.join(hosts)}; "
            "a recipe that did not warm them is incomplete")


# -- lockfile and failure mapping ----------------------------------------------------------

def lockfile_changed(changes: Sequence[Change], root: str = ".") -> str | None:
    """Path of a lockfile under ``root`` that the candidate changed, or None."""
    base = "" if root in ("", ".") else root.rstrip("/")
    for c in changes:
        if is_lockfile(c.path) and posixpath.dirname(c.path) == base:
            return c.path
    return None


def install_input_changed(changes: Sequence[Change], root: str = ".",
                          window_inputs: Sequence[str] = ()) -> str | None:
    """Path of a declared install input the candidate changed (design D7), or None.

    With ``recipe.window_inputs`` declared, a changed file that matches one of them (relative to ``root``) is the
    input. With none declared, the lockfile fallback applies as before.
    """
    if not window_inputs:
        return lockfile_changed(changes, root)
    hits = matching_inputs(window_inputs, [c.path for c in changes], root)
    return hits[0] if hits else None


@dataclass(frozen=True)
class InstallOutcome:
    kind: Literal["ok", "infra", "retryable"]
    reason: str = ""


def install_excerpt(result: ExecResult, blocked: Sequence[str] = ()) -> str:
    """A bounded, printable description of a failed install (never the whole log)."""
    if result.run_state is not RunState.EXITED:
        head = f"install {result.run_state.value}"
    else:
        head = f"install exited {result.exit_code}"
    tail = (result.stderr_text.strip() or result.stdout_text.strip())[-TAIL_CHARS:]
    text = head + (f": {tail}" if tail else "")
    if blocked:
        text += f"\nhosts blocked by the sandbox network policy: {', '.join(blocked)}"
    return text


def classify_install(phase: Literal["baseline", "gate"], lock_changed: bool,
                     result: ExecResult | None, blocked: Sequence[str] = ()) -> InstallOutcome:
    """Design D6. A failure the agent could have caused is retryable only in a gate after a lockfile change."""
    if result is None or _ok(result):
        return InstallOutcome("ok")
    reason = install_excerpt(result, blocked)
    if result.run_state is RunState.SANDBOX_DIED or phase == "baseline" or not lock_changed:
        return InstallOutcome("infra", reason)
    return InstallOutcome("retryable", reason)


def install_failed_result(reason: str) -> GateResult:
    """The red result for a retryable install failure; S2's ``judge`` is not called (design, resolved 1)."""
    return GateResult(status=GateStatus.RED, failing_set=(INSTALL_KEY,),
                      feedback=(FeedbackItem(INSTALL_KEY, False, reason),), reason=reason)
