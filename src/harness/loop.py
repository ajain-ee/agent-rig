"""The host-driven loop (S6, PRD §7 steps 9 to 13).

One iteration: run the writer (first session, or resumed), classify it, extract the patch, check it on the
host (rejection, no change, diff size), run the gate, then decide. The decisions are in ``design.md``
D6 to D12 and ``specs/writer-loop``. The loop never trusts the writer VM: what it uses is the classified
result, a patch that intake validates, and the gate's host-computed feedback.

Everything that touches a VM or a model is passed in, so the loop is tested with scripted callables.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Mapping, Sequence

from . import budget as budget_mod, safefs
from .budget import MIN_SESSION_BUDGET_USD, CostPoint
from .gate.gate import GateInfra, run_gate
from .gate.intake import KIND_AGENT, KIND_SIZE, PatchRejected, prepare_candidate
from .runstore import OUTCOME_ESCALATE, OUTCOME_GATED
from .sandbox.base import SandboxError
from .verdict.types import GateStatus, to_jsonable
from .writer.extract import extract_patch
from .writer.limits import Limits
from .writer.session import SessionClass, SessionResult, record_session, run_session
from .writer.teaching import no_change_message, red_message, rejection_message
from .writer.vm import WriterVM

NO_CHANGE_KEY = "no-change"


@dataclass(frozen=True)
class LoopOutcome:
    outcome: str                      # ``gated`` or ``escalate``
    reason: str | None = None         # the escalation reason (``loop``, ``limit``, ``infra``, ``no-change``)
    detail: str = ""                  # one readable line for the report
    last_verified: int | None = None  # iteration of the last green gate
    iterations: int = 0
    history: tuple[str, ...] = field(default=())   # one line per iteration, for the report
    gate_record: dict | None = None   # the last green gate's record (also in gate-<n>.json), for S7


def _escalate(reason: str, detail: str, n: int, history: list[str]) -> LoopOutcome:
    return LoopOutcome(OUTCOME_ESCALATE, reason, detail, None, n, tuple(history))


def run_loop(adapter, repo: Path, run, policy, baseline: Mapping, injector, vm: WriterVM, briefing: str, *,
             limits: Limits, task_may_change: Sequence[str] = (),
             session: Callable[..., SessionResult] = run_session,
             extract: Callable[..., bytes] = extract_patch,
             check_patch: Callable = prepare_candidate,
             gate: Callable = run_gate,
             clock: Callable[[], float] = time.monotonic,
             ensure_vm: Callable[..., WriterVM] | None = None) -> LoopOutcome:
    """``ensure_vm(adapter, vm, injector, closed_hosts, log)`` runs before each resumed session and may return the
    VM with a new handle after an idle restart (``writer.vm.ensure_ready``); None skips it."""
    started = clock()
    turns_used = 0
    resume_id: str | None = None
    points: list[CostPoint] = []      # one per session: its conversation and the total it reported (budget.py)
    prompt = briefing
    prev_failing: frozenset[str] | None = None
    history: list[str] = []
    may_change = tuple(dict.fromkeys((*policy.may_change, *task_may_change)))
    run.log("writer.started", max_iterations=limits.max_iterations, max_turns=limits.turns,
            wall_clock_s=limits.wall_clock_s, diff_lines=limits.diff_lines)

    def finish(out: LoopOutcome) -> LoopOutcome:
        run.log("loop.ended", outcome=out.outcome, reason=out.reason, detail=out.detail,
                last_verified=out.last_verified, iterations=out.iterations)
        return out

    def decide(n: int, decision: str, reason: str | None = None, **fields) -> None:
        run.log("loop.decision", n=n, decision=decision, reason=reason, **fields)

    n = 0
    while True:
        n += 1
        time_left = limits.wall_clock_s - (clock() - started)
        if time_left <= 0:
            decide(n, "escalate", "limit", limit="wall-clock")
            return finish(_escalate("limit", f"the wall-clock limit of {limits.wall_clock_s:.0f}s was reached",
                                    n - 1, history))
        turns_left = limits.turns - turns_used
        if turns_left <= 0:
            decide(n, "escalate", "limit", limit="turns")
            return finish(_escalate("limit", f"the turn limit of {limits.turns} was reached", n - 1, history))

        # -- session -----------------------------------------------------------------------------
        # -- budget: the run-wide cap is what is left, passed to this session (design D2, D3) ----------
        spent_usd = budget_mod.spent(points)
        cap: float | None = None
        if spent_usd is not None:
            left = limits.budget_usd - spent_usd
            if left < MIN_SESSION_BUDGET_USD:
                decide(n, "escalate", "budget", spent=round(spent_usd, 4), budget=limits.budget_usd)
                return finish(_escalate("budget", _budget_detail(limits, spent_usd,
                                                              "too little is left to start another session"),
                                        n - 1, history))
            cap = budget_mod.cap_for(left)

        if ensure_vm is not None and n > 1:
            try:
                vm = ensure_vm(adapter, vm, injector, policy.network_registries, run.log)
            except SandboxError as exc:
                decide(n, "escalate", "infra", error="writer-vm")
                return finish(_escalate("infra", f"the writer VM could not be made ready for session {n}: {exc}",
                                        n - 1, history))
        try:
            result = session(adapter, vm, injector, k=n, prompt=prompt, resume_id=resume_id,
                             turns_left=turns_left, time_left=min(time_left, limits.session_timeout_s),
                             budget_cap=cap)
        except SandboxError as exc:
            decide(n, "escalate", "infra", error="session")
            return finish(_escalate("infra", f"the writer session could not run: {exc}", n, history))
        points.append(CostPoint(result.session_id or resume_id, result.cost_usd))
        result = replace(result, budget_cap_usd=cap, cost_usd_session=budget_mod.session_costs(points)[-1])
        record_session(run, result)
        turns_used += result.turns
        resume_id = result.session_id or resume_id

        if result.cls is not SessionClass.OK:
            reason, detail = _session_stop(result, limits, budget_mod.spent(points))
            history.append(f"{n}: session {result.cls.value}: {detail}")
            decide(n, "escalate", reason, session=result.cls.value)
            return finish(_escalate(reason, detail, n, history))

        # -- patch -------------------------------------------------------------------------------
        try:
            patch = extract(adapter, vm)
        except PatchRejected as exc:
            stop = _rejection(exc, n, limits, history, prev_failing)
            if isinstance(stop, LoopOutcome):
                decide(n, "escalate", stop.reason, rejected=exc.kind)
                return finish(stop)
            prev_failing, prompt = stop
            decide(n, "resume", "patch-rejected", rejected=exc.kind)
            continue
        except SandboxError as exc:
            decide(n, "escalate", "infra", error="extract")
            return finish(_escalate("infra", f"could not extract the patch: {exc}", n, history))
        run.log("writer.patch", n=n, bytes=len(patch))

        # -- host pre-check ------------------------------------------------------------------------
        try:
            with check_patch(repo, run.base_sha, patch, protected=policy.protected, generated=policy.generated,
                             may_change=may_change, scanner=None,
                             locked=_locked(policy)) as cand:
                changed, restored, diff_size = cand.result.changes, cand.result.restored, cand.result.diff_size
        except PatchRejected as exc:
            stop = _rejection(exc, n, limits, history, prev_failing)
            if isinstance(stop, LoopOutcome):
                decide(n, "escalate", stop.reason, rejected=exc.kind)
                return finish(stop)
            prev_failing, prompt = stop
            decide(n, "resume", "patch-rejected", rejected=exc.kind)
            continue

        if not changed:
            history.append(f"{n}: no change detected" + (f" (restored: {', '.join(restored)})" if restored else ""))
            key = frozenset({NO_CHANGE_KEY})
            if prev_failing == key:
                decide(n, "escalate", "no-change")
                return finish(_escalate("no-change", "the writer made no change twice in a row", n, history))
            if n >= limits.max_iterations:
                decide(n, "escalate", "limit", limit="retries")
                return finish(_escalate("limit", f"the retry limit of {limits.retries} was reached", n, history))
            prev_failing, prompt = key, no_change_message(limits.max_iterations - n)
            decide(n, "resume", "no-change")
            continue

        if diff_size > limits.diff_lines:
            history.append(f"{n}: diff size {diff_size} over the limit")
            decide(n, "escalate", "limit", limit="diff-size", diff_size=diff_size)
            return finish(_escalate("limit", f"the change is {diff_size} lines, over the limit of "
                                    f"{limits.diff_lines}", n, history))

        # -- gate ----------------------------------------------------------------------------------
        try:
            g = gate(adapter, repo, run, policy, baseline, patch, n, task_may_change=task_may_change)
        except PatchRejected as exc:
            stop = _rejection(exc, n, limits, history, prev_failing)
            if isinstance(stop, LoopOutcome):
                decide(n, "escalate", stop.reason, rejected=exc.kind)
                return finish(stop)
            prev_failing, prompt = stop
            decide(n, "resume", "patch-rejected", rejected=exc.kind)
            continue
        except (GateInfra, SandboxError) as exc:
            decide(n, "escalate", "infra", error="gate")
            return finish(_escalate("infra", f"the gate could not run: {exc}", n, history))

        record = _record_gate(run, n, g)
        status = g.result.status
        if status is GateStatus.GREEN:
            history.append(f"{n}: gate green")
            decide(n, "green", None, diff_size=diff_size)
            return finish(LoopOutcome(OUTCOME_GATED, None, f"the gate was green on iteration {n}", n, n,
                                      tuple(history), record))
        if status is GateStatus.ESCALATE_UNSTABLE:
            reason = g.result.reason or status.value
            history.append(f"{n}: gate {status.value}: {reason}")
            decide(n, "escalate", "unstable-check", gate=status.value)
            return finish(_escalate("unstable-check", reason, n, history))
        if status is not GateStatus.RED:
            reason = g.result.reason or status.value
            history.append(f"{n}: gate {status.value}: {reason}")
            decide(n, "escalate", "infra", gate=status.value)
            return finish(_escalate("infra", f"the gate ended {status.value}: {reason}", n, history))

        failing = frozenset(g.result.failing_set)
        history.append(f"{n}: gate red: {', '.join(sorted(failing)) or '(no failing set)'}")
        if prev_failing is not None and failing == prev_failing:
            decide(n, "escalate", "loop", failing=sorted(failing))
            return finish(_escalate("loop", "the same failing set twice in a row: "
                                    + (", ".join(sorted(failing)) or "(empty)"), n, history))
        if n >= limits.max_iterations:
            decide(n, "escalate", "limit", limit="retries", failing=sorted(failing))
            return finish(_escalate("limit", f"the retry limit of {limits.retries} was reached", n, history))
        prev_failing = failing
        prompt = red_message(g.result.feedback, g.intake.restored, limits.max_iterations - n)
        decide(n, "resume", "red", failing=sorted(failing), diff_size=diff_size)


def _locked(policy) -> tuple[str, ...]:
    recipe = getattr(policy, "recipe", None)
    return (recipe.setup,) if recipe is not None and recipe.setup else ()


def _record_gate(run, n: int, g) -> dict:
    """Write ``gate-<n>.json``: the engine's result and the gate's facts (findings feed S7's verdict)."""
    record = {
        "n": n,
        "result": to_jsonable(g.result),
        "restored": list(getattr(g.intake, "restored", ())),
        "intake_findings": [{"kind": f.kind, "message": f.message, "blocking": f.blocking}
                            for f in getattr(g.intake, "findings", ())],
        "lockfile_changed": getattr(g, "lockfile_changed", None),
        "recipe_digest": getattr(g, "recipe_digest", None),
        "image_identity": getattr(g, "image_identity", None),
        "reran": list(getattr(g, "reran", ())),
        "notes": list(getattr(g, "notes", ())),
    }
    safefs.write_new(run.root, run.rel / f"gate-{n}.json", json.dumps(record, indent=2) + "\n")
    return record


def _budget_detail(limits: Limits, spent_usd: float | None, why: str) -> str:
    return (f"the budget of ${limits.budget_usd:.2f} is used up: {why} (spent {budget_mod.usd(spent_usd)}, "
            "estimated; a cap can be passed by up to one turn)")


def _session_stop(result: SessionResult, limits: Limits, spent_usd: float | None = None) -> tuple[str, str]:
    """The reason and the report line for a session that did not end ``ok`` (design D6, D7)."""
    cls = result.cls
    if cls is SessionClass.BUDGET:
        return "budget", _budget_detail(limits, spent_usd, "the session stopped on its budget cap")
    if cls is SessionClass.TURNS:
        return "limit", f"the agent ran out of turns (the total limit is {limits.turns})"
    if cls is SessionClass.TIMEOUT:
        if result.new_requests > 0:
            return "limit", f"the session did not finish in time ({result.detail})"
        return "infra", ("the session timed out and the model injector saw no request, so the model was "
                         f"probably unreachable ({result.detail})")
    if cls is SessionClass.DIED:
        return "infra", f"the writer VM stopped during the session: {result.detail}"
    return "infra", f"the writer session failed: {result.detail}"


def _rejection(exc: PatchRejected, n: int, limits: Limits, history: list[str], prev_failing):
    """Act on a rejection by kind. Returns a ``LoopOutcome`` to stop, or ``(failing set, next prompt)``."""
    history.append(f"{n}: patch rejected ({exc.kind}): {exc.reason}")
    if exc.kind == KIND_SIZE:
        return _escalate("limit", f"the patch is over the size limit: {exc.reason}", n, history)
    if exc.kind != KIND_AGENT:
        return _escalate("infra", f"the patch could not be used: {exc.reason}", n, history)
    key = frozenset({f"patch:{exc.reason[:120]}"})
    if prev_failing == key:
        return _escalate("loop", f"the same rejected patch twice in a row: {exc.reason}", n, history)
    if n >= limits.max_iterations:
        return _escalate("limit", f"the retry limit of {limits.retries} was reached", n, history)
    return key, rejection_message(exc.reason, limits.max_iterations - n)
