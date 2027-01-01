"""Baseline stability: the stable set of several probe runs (spec: baseline-stability). Pure code.

A test id is *stable* when it is present in every run with the same status and the same instance
counts. Everything else in the union of ids is *unstable*. The gate judges stable ids only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from harness.verdict.types import Stability, TestResult, UnstableTest

ABSENT = "absent"
TOP_FLIPPERS = 5


@dataclass(frozen=True)
class StableSet:
    stable: tuple[TestResult, ...]
    unstable: tuple[UnstableTest, ...]
    total: int                      # size of the union of ids over all runs
    runs: int

    @property
    def share(self) -> float:
        return len(self.unstable) / self.total if self.total else 0.0


def _signature(t: TestResult | None) -> tuple:
    return (ABSENT,) if t is None else (t.status.value, t.count, t.failed_count)


def _label(t: TestResult | None) -> str:
    return ABSENT if t is None else t.status.value


def runs_agree(a: Sequence[TestResult], b: Sequence[TestResult]) -> bool:
    return {t.id: _signature(t) for t in a} == {t.id: _signature(t) for t in b}


def stable_set(runs: Sequence[Sequence[TestResult]]) -> StableSet:
    """Split the union of ids of ``runs`` into stable tests and unstable ids."""
    if not runs:
        return StableSet((), (), 0, 0)
    maps = [{t.id: t for t in run} for run in runs]
    ids = sorted(set().union(*maps))
    stable: list[TestResult] = []
    unstable: list[UnstableTest] = []
    for i in ids:
        seen = [m.get(i) for m in maps]
        sigs = [_signature(t) for t in seen]
        if all(s == sigs[0] for s in sigs):
            stable.append(seen[0])  # type: ignore[arg-type]  # present in every run, or all sigs would be ABSENT
        else:
            flips = sum(1 for a, b in zip(sigs, sigs[1:]) if a != b)
            unstable.append(UnstableTest(i, tuple(_label(t) for t in seen), flips))
    return StableSet(tuple(stable), tuple(unstable), len(ids), len(runs))


def needs_more_runs(runs: Sequence[Sequence[TestResult]], settings: Stability) -> bool:
    """The adaptive stop rule. Two agreeing runs stop the probe; otherwise it goes on to ``max_runs``."""
    n = len(runs)
    if n >= settings.max_runs:
        return False
    if n < max(settings.min_runs, 2):
        return True
    if runs_agree(runs[-1], runs[-2]):
        return False
    if n >= 3:
        before = {t.id for t in stable_set(runs[:-1]).stable}
        after = {t.id for t in stable_set(runs).stable}
        if before == after:
            return False                 # the last run taught nothing new
    return True


def top_flippers(unstable: Sequence[UnstableTest], limit: int = TOP_FLIPPERS) -> tuple[UnstableTest, ...]:
    return tuple(sorted(unstable, key=lambda u: (-u.flips, u.id))[:limit])


def unstable_reason(check_id: str, share: float, unstable: Sequence[UnstableTest], total: int,
                    threshold: float) -> str | None:
    """Text for an ``ESCALATE(unstable-check)``, or None when the check is within its threshold."""
    if share <= threshold:
        return None
    names = ", ".join(u.id for u in top_flippers(unstable))
    return (f"{check_id}: {len(unstable)} of {total} baseline tests are unstable between identical runs "
            f"({share:.0%}, over the threshold of {threshold:.0%}); most flipping: {names}")
