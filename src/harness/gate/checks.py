"""Run policy checks inside a prepared VM and turn the results into S2 outcomes (design D9, D10).

Evidence comes only from the adapter's ``ExecResult`` and from raw report files copied out
one name at a time; no other VM output is read as evidence.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Sequence

from ..sandbox.base import CopyError, ExecResult, SandboxAdapter, SandboxHandle, UnsafeFileError
from ..verdict.outcome import build_outcome
from ..verdict.types import CheckOutcome, CheckSpec, RunState

OUT_DIR = "/tmp/harness-out"            # $HARNESS_OUT inside the VM
MAX_REPORT_BYTES = 5_000_000
KILL_GRACE = 10.0

# Per-check timeout: a multiple of the baseline duration, bounded (design D9; tunable constants).
TIMEOUT_MULTIPLE = 3.0
TIMEOUT_FLOOR = 60.0
TIMEOUT_CEILING = 1800.0
DEFAULT_BASELINE_TIMEOUT = 900.0


def choose_timeout(baseline_duration: float | None) -> float:
    """Gate timeout from the baseline duration; a fixed default when there is none."""
    if baseline_duration is None:
        return DEFAULT_BASELINE_TIMEOUT
    return min(TIMEOUT_CEILING, max(TIMEOUT_FLOOR, TIMEOUT_MULTIPLE * baseline_duration))


@dataclass(frozen=True)
class RunnableCheck:
    spec: CheckSpec
    command: str


@dataclass(frozen=True)
class CheckRun:
    outcome: CheckOutcome
    exec: ExecResult
    notes: tuple[str, ...] = ()          # why a declared report is missing, for logs


def run_checks(adapter: SandboxAdapter, handle: SandboxHandle, checks: Sequence[RunnableCheck], *,
               workdir: str, timeouts: Mapping[str, float] | None = None,
               on_event: Callable[..., None] | None = None,
               event: str = "gate.check") -> dict[str, CheckRun]:
    """Run each check in order. A VM that died ends the loop: the rest are reported as ``sandbox-died``."""
    emit = on_event or (lambda event, **fields: None)
    results: dict[str, CheckRun] = {}
    scratch_root = Path(tempfile.mkdtemp(prefix="harness-reports-"))
    try:
        for check in checks:
            spec = check.spec
            timeout = (timeouts or {}).get(spec.id, DEFAULT_BASELINE_TIMEOUT)
            res = adapter.exec(handle, ["sh", "-c", f'mkdir -p "$HARNESS_OUT" && {check.command}'],
                               timeout=timeout, kill_grace=KILL_GRACE, workdir=workdir,
                               env={"HARNESS_OUT": OUT_DIR})
            notes: list[str] = []
            junit = coverage = None
            if res.run_state is not RunState.SANDBOX_DIED:
                junit = _copy(adapter, handle, spec.junit, scratch_root, notes)
                coverage = _copy(adapter, handle, spec.coverage, scratch_root, notes)
            outcome = build_outcome(spec, exit_code=res.exit_code, run_state=res.run_state,
                                    duration=res.duration, junit=junit, coverage=coverage)
            results[spec.id] = CheckRun(outcome, res, tuple(notes))
            emit(event, check=spec.id, vm=handle.name, run_state=res.run_state.value,
                 exit_code=res.exit_code, duration=round(res.duration, 3), notes=notes)
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)
    return results


def _copy(adapter, handle, name: str | None, scratch: Path, notes: list[str]) -> bytes | None:
    if name is None:
        return None
    try:
        got = adapter.copy_out_file(handle, OUT_DIR, name, scratch=scratch, max_bytes=MAX_REPORT_BYTES)
    except (CopyError, UnsafeFileError) as exc:
        notes.append(f"{name}: {exc}")
        return None
    if got.data is None:
        notes.append(f"{name}: {got.reason}")
    return got.data


def outcomes(runs: Mapping[str, CheckRun]) -> dict[str, CheckOutcome]:
    return {cid: r.outcome for cid, r in runs.items()}
