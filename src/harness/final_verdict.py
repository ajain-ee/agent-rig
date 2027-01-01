"""The final verdict (design D7, D12; spec final-verdict).

Computed on the host from the run folder's stored records (``gate-<n>.json``, ``intake-<n>.json``) and the
loop's outcome, never from anything the agent said. A ``gated`` run becomes ``PASS`` or ``PASS-WITH-FINDINGS``;
an escalation keeps its reason. A pass still needs the branch (branch.py); a failed branch turns it into infra.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from . import safefs
from .runstore import OUTCOME_ESCALATE, OUTCOME_GATED, OUTCOME_PASS, OUTCOME_PASS_WITH_FINDINGS

#: Findings that are listed but do not demote a ``PASS`` (design D7). Anything not here, including a kind this
#: module has never seen, is substantive: a new finding kind can only make the verdict stricter.
MINOR_KINDS = frozenset({
    "lockfile-changed", "build-config-changed", "protected-path-changed",
    "secret-scan-unavailable", "baseline-still-failing",
})
PER_TEST = "per-test"


class RecordError(Exception):
    """A stored record is missing or unreadable."""


@dataclass(frozen=True)
class FindingView:
    kind: str
    message: str
    source: str                       # engine | intake | gate
    minor: bool
    check_id: str | None = None
    subjects: tuple[str, ...] = ()


@dataclass(frozen=True)
class Verdict:
    outcome: str                      # pass | pass-with-findings | escalate | gated (not yet decided)
    reason: str | None = None
    detail: str = ""
    findings: tuple[FindingView, ...] = ()
    restored: tuple[str, ...] = ()
    reran: tuple[str, ...] = ()
    gate_notes: tuple[str, ...] = ()
    evidence: dict[str, str] = field(default_factory=dict)
    last_verified: int | None = None
    tree_sha: str | None = None
    iterations: int = 0
    history: tuple[str, ...] = ()

    @property
    def is_pass(self) -> bool:
        return self.outcome in (OUTCOME_PASS, OUTCOME_PASS_WITH_FINDINGS)

    @property
    def label(self) -> str:
        if self.outcome == OUTCOME_ESCALATE:
            return f"ESCALATE({self.reason})"
        return self.outcome.upper()


def read_record(run, name: str) -> dict:
    try:
        path = safefs.safe_path(run.root, run.rel / name)
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, safefs.UnsafePathError) as exc:
        raise RecordError(f"{name} cannot be read: {exc}") from exc
    if not isinstance(doc, dict):
        raise RecordError(f"{name} is not a JSON object")
    return doc


def _strs(value: Any) -> tuple[str, ...]:
    return tuple(str(x) for x in value) if isinstance(value, (list, tuple)) else ()


def _findings(gate: dict, intake: dict) -> tuple[tuple[FindingView, ...], bool]:
    """Every finding of the green gate, and whether any of them is blocking (which a green gate cannot have)."""
    out: list[FindingView] = []
    blocking = False
    result = gate.get("result") or {}
    engine = [f for f in result.get("findings") or [] if isinstance(f, dict)]
    for f in engine:
        kind = str(f.get("kind", "unknown"))
        blocking |= f.get("severity") == "blocking"
        out.append(FindingView(kind, str(f.get("message", "")), "engine", kind in MINOR_KINDS,
                               f.get("check_id"), _strs(f.get("subjects"))))
    seen = {(f.kind, f.message) for f in out}
    for source, items in (("intake", gate.get("intake_findings")), ("intake", intake.get("findings"))):
        for f in items or []:
            if not isinstance(f, dict):
                continue
            kind, message = str(f.get("kind", "unknown")), str(f.get("message", ""))
            if (kind, message) in seen:
                continue
            seen.add((kind, message))
            blocking |= bool(f.get("blocking"))
            out.append(FindingView(kind, message, source, kind in MINOR_KINDS))
    lock = gate.get("lockfile_changed")
    if lock:
        out.append(FindingView("lockfile-changed", f"install input changed (lockfile or declared window input): {lock}", "gate", True))
    covered = {f.check_id for f in out if f.kind == "per-test-comparison-unavailable"}
    for check_id, quality in sorted((result.get("evidence_quality") or {}).items()):
        if quality != PER_TEST and check_id not in covered:
            out.append(FindingView("weak-evidence", f"check {check_id} has {quality} evidence", "gate", False,
                                   check_id))
    return tuple(out), blocking


def final_verdict(run, loop_outcome) -> Verdict:
    """Map the loop's outcome and the stored records to a verdict (never raises for a bad record)."""
    base = dict(iterations=loop_outcome.iterations, history=tuple(loop_outcome.history))
    if loop_outcome.outcome == OUTCOME_ESCALATE:
        return Verdict(OUTCOME_ESCALATE, loop_outcome.reason, loop_outcome.detail,
                       last_verified=loop_outcome.last_verified, **base)
    if loop_outcome.outcome != OUTCOME_GATED or loop_outcome.last_verified is None:
        return Verdict(OUTCOME_ESCALATE, "infra", f"the loop ended {loop_outcome.outcome!r} with no verified patch",
                       **base)
    n = loop_outcome.last_verified

    def infra(detail: str) -> Verdict:
        return Verdict(OUTCOME_ESCALATE, "infra", detail, last_verified=n, **base)

    try:
        gate = read_record(run, f"gate-{n}.json")
        intake = read_record(run, f"intake-{n}.json")
    except RecordError as exc:
        return infra(f"the gate was green on iteration {n} but a record is missing: {exc}")
    result = gate.get("result") or {}
    if result.get("status") != "green":
        return infra(f"gate-{n}.json says {result.get('status')!r}, not green")
    tree = intake.get("tree_sha")
    if not isinstance(tree, str) or not tree:
        return infra(f"intake-{n}.json has no tree SHA")
    findings, blocking = _findings(gate, intake)
    if blocking:
        return infra(f"gate-{n}.json is green but carries a blocking finding")
    evidence = {str(k): str(v) for k, v in (result.get("evidence_quality") or {}).items()}
    substantive = [f for f in findings if not f.minor]
    outcome = OUTCOME_PASS_WITH_FINDINGS if substantive else OUTCOME_PASS
    return Verdict(outcome, None, loop_outcome.detail, findings, _strs(intake.get("restored")),
                   _strs(gate.get("reran")), _strs(gate.get("notes")), evidence, n, tree, **base)
