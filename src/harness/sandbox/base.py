"""Sandbox adapter interface, shared shapes and errors (design D1, D7).

Nothing here talks to ``sbx``. A backend implements :class:`SandboxAdapter`;
callers depend only on this module.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Iterator, Protocol, Sequence, runtime_checkable

from ..verdict.types import RunState

NAME_PREFIX = "harness-"
DEFAULT_AGENT = "shell"                       # a plain VM, no workspace mount: verifier VMs
ALLOWED_AGENTS = frozenset({"shell", "claude"})  # "claude": writer VMs (has `claude` installed)
MAX_NAME_LEN = 63  # sbx limit
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*[A-Za-z0-9]$")
_ROLE_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")

EventSink = Callable[..., None]  # called as sink("sandbox.created", name=...)


class SandboxError(Exception):
    """The sandbox backend failed or misbehaved."""


class CapabilityError(SandboxError):
    """The backend lacks capabilities the run needs (maps to ESCALATE(infra))."""

    def __init__(self, missing: Sequence["Capability"]):
        self.missing = tuple(sorted(missing, key=lambda c: c.value))
        super().__init__("missing sandbox capability: " + ", ".join(c.value for c in self.missing))


class CopyError(SandboxError):
    """A copy in or out failed. Carries the ``sbx`` exit code and message."""

    def __init__(self, message: str, returncode: int | None = None):
        self.returncode = returncode
        super().__init__(message)


class UnsafeFileError(SandboxError):
    """A file from a VM was refused on the host (symlink, wrong type, too big)."""


class Capability(str, Enum):
    OWN_KERNEL = "own-kernel"
    DOCKER_INSIDE = "docker-inside"
    EGRESS_ALLOWLIST = "egress-allowlist"
    PER_SANDBOX_NETWORK = "per-sandbox-network"
    SUBSCRIPTION_CREDENTIAL_INJECTION = "subscription-credential-injection"


# What every run needs from a backend. Repo-declared needs are out of scope (design D7).
HARNESS_REQUIRED = frozenset(
    {Capability.OWN_KERNEL, Capability.EGRESS_ALLOWLIST, Capability.PER_SANDBOX_NETWORK}
)


@dataclass(frozen=True)
class SandboxHandle:
    """A created VM. ``boot_id`` is the kernel boot id recorded right after creation."""

    name: str
    boot_id: str


@dataclass(frozen=True)
class ExecResult:
    """What one command run produced, as the host observed it (S2 contract)."""

    exit_code: int | None
    run_state: RunState
    duration: float
    stdout: bytes = b""
    stderr: bytes = b""
    truncated: bool = False
    reason: str = ""

    @property
    def stdout_text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    @property
    def stderr_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class FileResult:
    """One file copied out of a VM. ``data`` is None when refused or absent."""

    data: bytes | None
    reason: str = ""


@dataclass(frozen=True)
class PolicyEntry:
    host: str
    allowed: bool
    rule: str = ""
    reason: str = ""
    count: int = 0
    first_seen: str = ""
    last_seen: str = ""


class SandboxState(str, Enum):
    RUNNING = "running"
    STOPPED = "stopped"
    MISSING = "missing"


@dataclass(frozen=True)
class ProcResult:
    """Result of one host subprocess call."""

    returncode: int | None
    stdout: bytes = b""
    stderr: bytes = b""
    truncated: bool = False
    timed_out: bool = False


@runtime_checkable
class Runner(Protocol):
    """The one seam through which ``sbx`` is called (design D10)."""

    def run(self, argv: Sequence[str], *, input: bytes | None = None,
            timeout: float | None = None, max_bytes: int | None = None) -> ProcResult: ...


class SandboxAdapter(Protocol):
    def capabilities(self) -> frozenset[Capability]: ...

    def create(self, name: str, *, network_allow: Sequence[str] = (),
               agent: str = "shell") -> SandboxHandle: ...

    def exec(self, handle: SandboxHandle, command: Sequence[str], *, timeout: float,
             kill_grace: float = 5.0, stdin: bytes | None = None,
             env: dict[str, str] | None = None, workdir: str | None = None) -> ExecResult: ...

    # A directory copied onto an existing directory merges: it adds files, overwrites same-named ones and keeps
    # files only the destination has.
    def copy_in(self, handle: SandboxHandle, host_src: Path, vm_dest: str) -> None: ...

    # An opaque string naming the VM's sandbox image, or None when the sandbox cannot say. Never raises.
    def image_identity(self, handle: SandboxHandle) -> str | None: ...

    def copy_out_file(self, handle: SandboxHandle, vm_dir: str, name: str, *,
                      scratch: Path, max_bytes: int) -> FileResult: ...

    def destroy(self, handle: SandboxHandle | str) -> None: ...

    def allow_network(self, handle: SandboxHandle, resources: Sequence[str]) -> None: ...

    def revoke_network(self, handle: SandboxHandle, resources: Sequence[str]) -> None: ...

    def restart(self, handle: SandboxHandle) -> SandboxHandle: ...

    def reattach(self, handle: SandboxHandle) -> SandboxHandle: ...

    def reachable(self, handle: SandboxHandle, host: str, *, timeout: float = 5.0) -> bool: ...

    def chown_tree(self, handle: SandboxHandle, vm_path: str) -> None: ...

    def state(self, handle: SandboxHandle | str) -> SandboxState: ...

    def policy_log(self, handle: SandboxHandle | str) -> list[PolicyEntry]: ...

    def list_names(self, prefix: str = "") -> list[str]: ...

    def destroy_prefix(self, prefix: str) -> list[str]: ...


def require(adapter: SandboxAdapter, needed: frozenset[Capability] = HARNESS_REQUIRED) -> None:
    """Raise :class:`CapabilityError` naming every capability ``adapter`` lacks."""
    missing = needed - adapter.capabilities()
    if missing:
        raise CapabilityError(sorted(missing, key=lambda c: c.value))


def sandbox_name(run_id: str, role: str, n: int | None = None) -> str:
    """``harness-<run id>-<role>[-<n>]`` (design D6). Validated against ``sbx`` rules."""
    if not _ROLE_RE.fullmatch(role):
        raise ValueError(f"invalid sandbox role: {role!r}")
    name = f"{NAME_PREFIX}{run_id}-{role}" + (f"-{n}" if n is not None else "")
    validate_name(name)
    return name


def validate_agent(agent: str) -> str:
    """Only built-in agents: ``sbx create`` also takes kit references (directories, ZIP, git, OCI)."""
    if agent not in ALLOWED_AGENTS:
        raise ValueError(f"unsupported sandbox agent {agent!r}; allowed: {sorted(ALLOWED_AGENTS)}")
    return agent


def validate_name(name: str) -> str:
    if not name.startswith(NAME_PREFIX):
        raise ValueError(f"sandbox name must start with {NAME_PREFIX!r}: {name!r}")
    if len(name) > MAX_NAME_LEN or not _NAME_RE.fullmatch(name):
        raise ValueError(f"invalid sandbox name: {name!r}")
    return name


@contextmanager
def sandbox_session(adapter: SandboxAdapter, name: str, *,
                    network_allow: Sequence[str] = (), agent: str = "shell") -> Iterator[SandboxHandle]:
    """Create a VM and destroy it on exit, on error and on interrupt (design D6).

    A destroy failure never hides the error that was already in flight; the
    adapter has logged ``sandbox.destroy_failed`` so the orphan can be found.
    """
    handle = adapter.create(name, network_allow=network_allow, agent=agent)
    try:
        yield handle
    except BaseException:
        try:
            adapter.destroy(handle)
        except SandboxError:
            pass
        raise
    else:
        adapter.destroy(handle)
