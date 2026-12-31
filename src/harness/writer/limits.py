"""Loop limits and caps (design D12). Constants first; policy keys for them are a later change to S1."""

from __future__ import annotations

DEFAULT_RETRIES = 3                 # gates allowed = retries + 1
TOTAL_TURNS = 60                    # across all sessions of a run
WALL_CLOCK_S = 45 * 60              # from the first session, gate time included
SESSION_TIMEOUT_S = 30 * 60         # per session, further capped by the time left
DIFF_LINES = 1500                   # S5's ``diff_size``
BRIEFING_FILE_CAP = 16 * 1024       # bytes per quoted repo file
TEACHING_CAP = 4000                 # characters
MESSAGE_RECORD_CAP = 2000           # characters of the agent's final message kept in ``session-<k>.json``


from dataclasses import dataclass  # noqa: E402

from ..budget import DEFAULT_BUDGET_USD  # noqa: E402


@dataclass(frozen=True)
class Limits:
    """The limits one run enforces (design D12)."""

    retries: int = DEFAULT_RETRIES
    turns: int = TOTAL_TURNS
    wall_clock_s: float = WALL_CLOCK_S
    session_timeout_s: float = SESSION_TIMEOUT_S
    diff_lines: int = DIFF_LINES
    budget_usd: float = DEFAULT_BUDGET_USD   # run-wide, estimated (budget.py)

    @property
    def max_iterations(self) -> int:
        return self.retries + 1


def limits_for(policy, budget_usd: float | None = None) -> Limits:
    """``retries`` from the ``standard`` path of the policy when it sets one, else the default; the budget as given."""
    path = policy.paths.get("standard") if policy.paths else None
    retries = path.retries if path is not None and path.retries is not None else DEFAULT_RETRIES
    if budget_usd is None:
        return Limits(retries=retries)
    return Limits(retries=retries, budget_usd=budget_usd)
