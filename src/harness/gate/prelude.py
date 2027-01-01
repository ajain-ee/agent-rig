"""The prelude: harness-owned guards that run in a VM before any setup step (spec environment-prelude).

A guard is admitted only when it is stack-free (no language, package manager, build tool or test runner is named)
and it fails intermittently or invisibly at discovery, so a recipe author cannot be relied on to find it. Anything
else is text in the image notes and a line in the recipe (``docs/recipe-contract.md``).

``PRELUDE_VERSION`` is part of the recipe digest: changing a guard means changing the version.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from ..sandbox.base import SandboxAdapter, SandboxHandle
from ..verdict.types import RunState

PRELUDE_VERSION = 1

APT_WAIT_SECONDS = 60
APT_POLL_SECONDS = 0.5
APT_TIMEOUT_EXIT = 3
_APT_MARK = "harness-prelude:apt-idle"

# Polls /proc, so it needs no package beyond the base image. Exit 3 when the time runs out.
APT_IDLE_SCRIPT = (
    f': {_APT_MARK}; i=0; max=$(( {APT_WAIT_SECONDS} * 2 )); '
    'while [ "$i" -lt "$max" ]; do busy=0; '
    'for f in /proc/[0-9]*/comm; do '
    'case "$(cat "$f" 2>/dev/null)" in apt-get|apt|dpkg) busy=1; break;; esac; done; '
    '[ "$busy" = 0 ] && exit 0; i=$((i + 1)); sleep 0.5; done; exit ' + str(APT_TIMEOUT_EXIT)
)


@dataclass(frozen=True)
class GuardOutcome:
    outcome: str                 # "ok" | "timeout" | "error"
    detail: str = ""


@dataclass(frozen=True)
class Guard:
    name: str
    reason: str                              # why it is in the prelude: stack-free and intermittent or invisible
    run: Callable[[SandboxAdapter, SandboxHandle, str], GuardOutcome]
    commands: tuple[str, ...] = ()           # the shell it runs, for the stack-name scan


def _apt_idle(adapter: SandboxAdapter, handle: SandboxHandle, vm_dir: str) -> GuardOutcome:
    res = adapter.exec(handle, ["sh", "-c", APT_IDLE_SCRIPT], timeout=APT_WAIT_SECONDS + 30, kill_grace=5)
    if res.run_state is RunState.EXITED and res.exit_code == 0:
        return GuardOutcome("ok")
    if res.run_state is RunState.EXITED and res.exit_code == APT_TIMEOUT_EXIT:
        return GuardOutcome("timeout", f"an apt process was still running after {APT_WAIT_SECONDS}s")
    return GuardOutcome("error", f"{res.run_state.value} {res.exit_code}")   # never a failure of the run


def _owned_tree(adapter: SandboxAdapter, handle: SandboxHandle, vm_dir: str) -> GuardOutcome:
    adapter.chown_tree(handle, vm_dir)
    return GuardOutcome("ok")


GUARDS: tuple[Guard, ...] = (
    Guard("apt-idle",
          "stack-free: waits for a package-manager process of the base OS; intermittent: every VM boot runs an "
          "index update for about 10 s and a setup step that starts inside it fails on the lock only sometimes",
          _apt_idle, (APT_IDLE_SCRIPT,)),
    Guard("owned-tree",
          "stack-free: copied files keep the host uid; intermittent or invisible: a setup step fails on write "
          "access only for the files it touches, and the host user differs between machines",
          _owned_tree, ("chown -R agent:agent <tree>",)),
)


def run_prelude(adapter: SandboxAdapter, handle: SandboxHandle, vm_dir: str, *,
                emit: Callable[..., None] | None = None,
                clock: Callable[[], float] = time.monotonic) -> dict[str, GuardOutcome]:
    """Run every guard in order and log one event each. A timeout is an event, never a failure."""
    log = emit or (lambda event, **fields: None)
    done: dict[str, GuardOutcome] = {}
    for guard in GUARDS:
        started = clock()
        out = guard.run(adapter, handle, vm_dir)
        seconds = round(clock() - started, 3)
        done[guard.name] = out
        log("prelude.guard", name=guard.name, outcome=out.outcome, seconds=seconds, version=PRELUDE_VERSION)
        if guard.name == "apt-idle" and out.outcome == "timeout":
            log("prelude.apt-timeout", seconds=seconds, detail=out.detail)
    return done
