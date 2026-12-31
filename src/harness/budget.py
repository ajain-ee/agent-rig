"""Run cost and budget rules (design D1 to D5; spec budget-meter).

``total_cost_usd`` in a ``claude`` result is the running total of the whole conversation, not that call's own
cost (spike, 2026-12-30). So the run's spent cost is the latest total per conversation (``session_id``), summed
across conversations. ``--max-budget-usd`` caps one call only, so each session gets what is left.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

DEFAULT_BUDGET_USD = 10.00           # generous on purpose (design D5); tuned later on real projects
MIN_SESSION_BUDGET_USD = 0.50        # below this a session is cut off after one turn (design D3)


class BudgetError(ValueError):
    """The budget value is unusable. ``source`` is ``flag`` or ``policy``."""

    def __init__(self, message: str, source: str):
        super().__init__(message)
        self.source = source


@dataclass(frozen=True)
class CostPoint:
    """One session's reported cost: its conversation and the total ``claude`` printed."""

    session_id: str | None
    total: float | None


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value >= 0 else None


def spent(points: Sequence[CostPoint]) -> float | None:
    """The run's cost so far, or None when any session reported no usable cost.

    Per conversation the largest total wins (it is cumulative, so it is the last one; ``max`` also keeps a
    glitchy decrease from lowering the cost). A result without a session id cannot be chained, so it counts alone.
    """
    chains: dict[object, float] = {}
    for i, p in enumerate(points):
        total = _number(p.total)
        if total is None:
            return None
        key = p.session_id if p.session_id else ("alone", i)
        chains[key] = max(chains.get(key, 0.0), total)
    return sum(chains.values())


def session_costs(points: Sequence[CostPoint]) -> list[float | None]:
    """Each session's own cost: its total minus the previous total of the same conversation (for the report only)."""
    last: dict[str, float] = {}
    out: list[float | None] = []
    for p in points:
        total = _number(p.total)
        if total is None:
            out.append(None)
            continue
        before = last.get(p.session_id, 0.0) if p.session_id else 0.0
        out.append(round(max(total - before, 0.0), 6))
        if p.session_id:
            last[p.session_id] = max(before, total)
    return out


def remaining(budget: float, spent_usd: float | None) -> float | None:
    return None if spent_usd is None else budget - spent_usd


def cap_for(remaining_usd: float) -> float:
    """The ``--max-budget-usd`` value: what is left, to four decimals (never rounded up past what is left)."""
    return math.floor(remaining_usd * 10_000 + 1e-6) / 10_000


def resolve_budget(flag: float | None, policy) -> float:
    """``--budget``, else the ``standard`` path's ``budget_usd``, else the default. Raises :class:`BudgetError`."""
    if flag is not None:
        source, value = "flag", flag
    else:
        path = policy.paths.get("standard") if getattr(policy, "paths", None) else None
        if path is not None and path.budget_usd is not None:
            source, value = "policy", path.budget_usd
        else:
            source, value = "default", DEFAULT_BUDGET_USD
    number = _number(value)
    if number is None or number <= MIN_SESSION_BUDGET_USD:
        raise BudgetError(f"the budget ({value!r}) must be a number above the minimum session budget "
                          f"of ${MIN_SESSION_BUDGET_USD:.2f}", source)
    return number


def usd(value: float | None) -> str:
    return "unavailable" if value is None else f"${value:.4f}"
