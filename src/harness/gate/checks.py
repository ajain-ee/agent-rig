"""Run policy checks inside a prepared VM and turn the results into S2 outcomes (design D9, D10).

Evidence comes only from the adapter's ``ExecResult`` and from raw report files copied out
one name at a time; no other VM output is read as evidence.
"""

from __future__ import annotations

import posixpath
import shlex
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
MAX_REPORT_FILES = 1000
MAX_MERGED_BYTES = 50 * 1024 * 1024       # the parser cap
CLEAR_FAILED = "harness: cannot clear report locations"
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
            res = adapter.exec(handle, ["sh", "-c", check_script(spec, check.command)],
                               timeout=timeout, kill_grace=KILL_GRACE, workdir=workdir,
                               env={"HARNESS_OUT": OUT_DIR})
            notes: list[str] = []
            junit = coverage = None
            files: list[tuple[str, bytes]] | None = None
            error: str | None = None
            if res.run_state is not RunState.SANDBOX_DIED:
                if CLEAR_FAILED.encode() in res.stderr:
                    error = "stale report locations could not be cleared before the run"
                    notes.append(error)
                elif isinstance(spec.junit, tuple):
                    files, error = _collect(adapter, handle, spec.junit, workdir, scratch_root, notes)
                else:
                    junit = _copy(adapter, handle, spec.junit, scratch_root, notes)
                coverage = _copy(adapter, handle, spec.coverage, scratch_root, notes)
            outcome = build_outcome(spec, exit_code=res.exit_code, run_state=res.run_state,
                                    duration=res.duration, junit=junit, junit_files=files,
                                    junit_error=error, coverage=coverage)
            results[spec.id] = CheckRun(outcome, res, tuple(notes))
            emit(event, check=spec.id, vm=handle.name, run_state=res.run_state.value,
                 exit_code=res.exit_code, duration=round(res.duration, 3), notes=notes)
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)
    return results


def clear_commands(spec: CheckSpec) -> list[str]:
    """Shell commands that remove every file the check's declared reports could be, so that a report found
    after the run was written by that run. Patterns run under the project root, never follow symlinks."""
    cmds: list[str] = []
    for name in (spec.coverage, spec.junit if isinstance(spec.junit, str) else None):
        if name:
            cmds.append(f'rm -f -- "$HARNESS_OUT"/{shlex.quote(name)}')
    if isinstance(spec.junit, tuple):
        for pat in spec.junit:
            if _unsafe_pattern(pat):
                continue                  # refused at collection time, with a reason
            cmds.append(f"find . -type f -path {shlex.quote('./' + pat)} -delete")
    return cmds


def check_script(spec: CheckSpec, command: str) -> str:
    """The shell text of one check run: make the output directory, clear old reports, then the command."""
    clear = " && ".join(clear_commands(spec))
    if not clear:
        return f'mkdir -p "$HARNESS_OUT" && {command}'
    return (f'{{ mkdir -p "$HARNESS_OUT" && {clear}; }} || {{ echo {shlex.quote(CLEAR_FAILED)} >&2; exit 125; }}; '
            f"{command}")


def _unsafe_pattern(pat: str) -> bool:
    parts = pat.split("/")
    return (not pat or pat.startswith("/") or ".." in parts or "\x00" in pat or "\\" in pat
            or "\n" in pat)


def _collect(adapter, handle, patterns: tuple[str, ...], workdir: str, scratch: Path,
             notes: list[str]) -> tuple[list[tuple[str, bytes]] | None, str | None]:
    """Expand report patterns under the project root and copy the files out one at a time.

    Returns ``(files, None)``, ``(None, None)`` when nothing matched, or ``(None, reason)`` for a misconfigured
    check (an unsafe pattern, too many files, a file that cannot be read, or too much data)."""
    found: list[str] = []
    for pat in patterns:
        if _unsafe_pattern(pat):
            reason = f"report pattern {pat!r} resolves outside the project root"
            notes.append(reason)
            return None, reason
        res = adapter.exec(handle, ["sh", "-c", 'find . -type f -path "$1" -print0', "sh", "./" + pat],
                           timeout=60.0, kill_grace=KILL_GRACE, workdir=workdir)
        if res.run_state is not RunState.EXITED or res.exit_code != 0:
            reason = f"could not list report files for {pat!r}"
            notes.append(reason)
            return None, reason
        if res.truncated:
            reason = f"report pattern {pat!r} matches more than {MAX_REPORT_FILES} files"
            notes.append(reason)
            return None, reason
        found += [p for p in res.stdout.decode("utf-8", "replace").split("\0") if p]
        if len(set(found)) > MAX_REPORT_FILES:
            reason = f"report patterns match more than {MAX_REPORT_FILES} files"
            notes.append(reason)
            return None, reason
    paths = sorted(set(found))
    if not paths:
        return None, None
    files: list[tuple[str, bytes]] = []
    total = 0
    for rel in paths:
        norm = posixpath.normpath(rel)
        vm_dir = posixpath.join(workdir, posixpath.dirname(norm)).rstrip("/") or "/"
        name = posixpath.basename(norm)
        try:
            got = adapter.copy_out_file(handle, vm_dir, name, scratch=scratch, max_bytes=MAX_REPORT_BYTES)
        except (CopyError, UnsafeFileError) as exc:
            reason = f"{norm}: {exc}"
            notes.append(reason)
            return None, reason
        if got.data is None:
            reason = f"{norm}: {got.reason}"
            notes.append(reason)
            return None, reason
        total += len(got.data)
        if total > MAX_MERGED_BYTES:
            reason = f"report files total over {MAX_MERGED_BYTES} bytes"
            notes.append(reason)
            return None, reason
        files.append((norm, got.data))
    return files, None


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
