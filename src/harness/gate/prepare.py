"""Prepare a verifier VM: copy the tree in, install dependencies in a network window (design D1, D2, D6, D13).

Order is fixed and verified, because the window is the only time a VM can reach the network:

    copy tree (empty destination) -> chown -> open window -> install
        -> (always) revoke -> restart -> probe closed -> hidden files -> return

Removing a rule does not close an open connection (Spike 1), so the VM is restarted; the
probe afterwards is a health check against honest failure, not a trust decision.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence

from ..sandbox.base import ExecResult, SandboxAdapter, SandboxError, SandboxHandle
from ..verdict.types import FeedbackItem, GateResult, GateStatus, RunState
from .intake import Change
from .paths import is_lockfile

VM_DIR = "/work"
INSTALL_TIMEOUT = 1800.0
INSTALL_KILL_GRACE = 15.0
TAIL_CHARS = 2000
INSTALL_KEY = "install:failed"


class NetworkNotClosed(SandboxError):
    """A window host is still reachable after revoke and restart (maps to ESCALATE(infra))."""


@dataclass(frozen=True)
class PrepareSpec:
    install: str | None = None
    root: str = "."
    registries: tuple[str, ...] = ()
    vm_dir: str = VM_DIR
    install_timeout: float = INSTALL_TIMEOUT

    @property
    def workdir(self) -> str:
        return self.vm_dir if self.root in ("", ".") else posixpath.join(self.vm_dir, self.root)


@dataclass(frozen=True)
class PrepareResult:
    handle: SandboxHandle                    # use this one: the VM was restarted
    install: ExecResult | None = None        # None when no install ran
    blocked_hosts: tuple[str, ...] = ()      # hosts the policy log shows blocked (set on a failed install)

    @property
    def install_ok(self) -> bool:
        return self.install is None or (self.install.run_state is RunState.EXITED and self.install.exit_code == 0)


def prepare(adapter: SandboxAdapter, handle: SandboxHandle, tree_dir: Path, spec: PrepareSpec, *,
            hidden: Sequence[tuple[Path, str]] = ()) -> PrepareResult:
    """Make ``handle`` ready to run checks. Raises :class:`SandboxError` (infra) on adapter trouble."""
    _require_absent(adapter, handle, spec.vm_dir)
    adapter.copy_in(handle, Path(tree_dir), spec.vm_dir)
    adapter.chown_tree(handle, spec.vm_dir)

    install: ExecResult | None = None
    blocked: tuple[str, ...] = ()
    if spec.install:
        windowed = bool(spec.registries)
        if windowed:
            adapter.allow_network(handle, spec.registries)
        try:
            install = adapter.exec(handle, ["sh", "-c", spec.install], timeout=spec.install_timeout,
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

    if install is None or _ok(install):
        for src, dest in hidden:       # never before the window is confirmed closed
            adapter.copy_in(handle, Path(src), dest)
            adapter.chown_tree(handle, dest)
    return PrepareResult(handle, install, blocked)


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


# -- lockfile and failure mapping ----------------------------------------------------------

def lockfile_changed(changes: Sequence[Change], root: str = ".") -> str | None:
    """Path of a lockfile under ``root`` that the candidate changed, or None."""
    base = "" if root in ("", ".") else root.rstrip("/")
    for c in changes:
        if is_lockfile(c.path) and posixpath.dirname(c.path) == base:
            return c.path
    return None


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
