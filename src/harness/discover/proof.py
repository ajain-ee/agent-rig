"""The proof loop's measuring step: run the real baseline for a proposal and classify each check (design D7).

The harness, not the model, decides. Each check ends as ``ok``, ``already-failing``, ``cannot-run``, ``no-tests`` or
``too-fast``. ``cannot-run`` and ``no-tests`` are the ones a retry can fix.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from .. import policy as policy_mod
from ..gate.baseline import BaselineCache, BaselineInfra, run_baseline
from ..gate.checks import RunnableCheck
from ..recipe import RecipeError
from ..repo_scan import printable
from ..verdict.types import FAILING_STATUSES, CheckOutcome, RunState
from . import proposal
from .proposal import COMMENTED, DROPPED, LIVE, ProposedCheck

OK, ALREADY_FAILING, CANNOT_RUN, NO_TESTS, TOO_FAST = "ok", "already-failing", "cannot-run", "no-tests", "too-fast"
TOO_FAST_SECONDS = 1.0
NOT_FOUND_CODES = (126, 127)
RETRYABLE = (CANNOT_RUN, NO_TESTS)


@dataclass(frozen=True)
class Verdict:
    check_id: str
    kind: str
    detail: str


@dataclass
class Proof:
    verdicts: dict[str, Verdict] = field(default_factory=dict)
    stop: str | None = None              # the baseline could not run at all (for example the install failed)
    from_cache: bool = False

    @property
    def retryable(self) -> list[Verdict]:
        return [v for v in self.verdicts.values() if v.kind in RETRYABLE]


def classify_outcome(o: CheckOutcome) -> Verdict:
    """One check's baseline outcome as a verdict. Host-observed facts only; the model's own results are not used."""
    took = f"{o.duration:.0f}s" if o.duration is not None else "?"
    cid = o.check_id
    if o.run_state is RunState.TIMED_OUT:
        return Verdict(cid, CANNOT_RUN, f"timed out ({took})")
    if o.run_state is RunState.SANDBOX_DIED:
        return Verdict(cid, CANNOT_RUN, "the sandbox stopped while it ran")
    if o.exit_code in NOT_FOUND_CODES:
        return Verdict(cid, CANNOT_RUN, f"exit {o.exit_code}: the command or its tool was not found in the sandbox")
    if o.tests is not None:
        if not o.tests:
            return Verdict(cid, NO_TESTS, "the junit report has zero tests")
        failing = [t for t in o.tests if t.status in FAILING_STATUSES]
        if failing:
            return Verdict(cid, ALREADY_FAILING, f"{len(failing)} of {len(o.tests)} tests already fail at the base commit")
        if o.exit_code not in (0, None):
            return Verdict(cid, ALREADY_FAILING, f"exits {o.exit_code} at the base commit though no test failed")
        return Verdict(cid, OK, f"{len(o.tests)} tests pass ({took})")
    if o.exit_code not in (0, None):
        return Verdict(cid, ALREADY_FAILING, f"exits {o.exit_code} at the base commit ({took})")
    if o.duration is not None and o.duration < TOO_FAST_SECONDS:
        return Verdict(cid, TOO_FAST, f"exits 0 in {took} with no report")
    return Verdict(cid, OK, f"exits 0 ({took})")


def proof_text(checks: Sequence[ProposedCheck], install: str | None, registries: Sequence[str], sha: str) -> str:
    """The policy the baseline runs: only live checks, no baseline comments, so the cache key is stable."""
    plain = [ProposedCheck(c.id, c.run, c.junit, c.coverage, c.source, c.evidence) for c in checks if c.state == LIVE]
    return proposal.render(plain, install=install, registries=registries, sha=sha)


def prove(checks: Sequence[ProposedCheck], *, install: str | None, registries: Sequence[str], adapter, repo: Path,
          run, store_root: Path, tool_versions: str,
          baseline_fn: Callable = run_baseline) -> Proof:
    """Run the baseline for the live checks. A check the engine cannot use at all (timed out, report missing, VM died)
    is named in its message: it becomes ``cannot-run`` and the baseline is run again without it."""
    proof = Proof()
    live = [c for c in checks if c.state == LIVE]
    for _ in range(len(live) + 1):
        if not live:
            return proof
        text = proof_text(live, install, registries, run.base_sha)
        data = policy_mod.parse_yaml(text.encode())
        policy, errors = policy_mod.validate_policy(data, policy_mod.policy_hash(text.encode()), ())
        if policy is None:
            proof.stop = f"internal: the proof policy is invalid: {'; '.join(errors)}"
            return proof
        runnable = [RunnableCheck(c.spec, c.run) for c in policy.checks]
        try:
            result = baseline_fn(adapter, repo, run, policy, runnable, BaselineCache(store_root),
                                 tool_versions=tool_versions)
        except RecipeError as exc:                       # includes HostsNotApproved: no window opened, the host is named
            proof.stop = printable(exc.reason, 900)
            return proof
        except BaselineInfra as exc:
            culprit = next((c for c in live if f"{c.id}:" in exc.reason and not exc.reason.startswith("baseline install")),
                           None)
            if culprit is None:
                proof.stop = printable(exc.reason, 900)
                return proof
            proof.verdicts[culprit.id] = Verdict(culprit.id, CANNOT_RUN, printable(exc.reason, 300))
            live = [c for c in live if c.id != culprit.id]
            continue
        proof.from_cache = result.from_cache
        for c in live:
            proof.verdicts[c.id] = classify_outcome(result.outcomes[c.id])
        return proof
    return proof


def apply(checks: Sequence[ProposedCheck], proof: Proof) -> None:
    """Write each verdict onto its check: kept live, flagged, commented out or dropped."""
    for c in checks:
        v = proof.verdicts.get(c.id)
        if v is None:
            continue
        c.baseline = f"{v.kind}: {v.detail}"
        if v.kind == CANNOT_RUN:
            c.state, c.reason = COMMENTED, f"cannot run in the sandbox: {v.detail}"
        elif v.kind == NO_TESTS:
            c.state, c.reason = DROPPED, f"ran zero tests at the base commit ({v.detail})"
        elif v.kind == TOO_FAST:
            c.warnings.append("WARNING: it finished in under a second without a report; confirm it checks something")
        elif v.kind == ALREADY_FAILING:
            c.warnings.append("WARNING: it already fails at the base commit; the gate compares against that, so the "
                              "agent is not blamed for it")
