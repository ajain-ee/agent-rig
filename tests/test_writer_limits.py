"""Design D12: the loop's limits are positive constants in one place."""

from harness.writer import limits


def test_limits_are_positive_and_sane():
    for name in ("DEFAULT_RETRIES", "TOTAL_TURNS", "WALL_CLOCK_S", "SESSION_TIMEOUT_S", "DIFF_LINES",
                 "BRIEFING_FILE_CAP", "TEACHING_CAP", "MESSAGE_RECORD_CAP"):
        assert getattr(limits, name) > 0, name
    assert limits.SESSION_TIMEOUT_S <= limits.WALL_CLOCK_S
    assert (limits.DEFAULT_RETRIES, limits.TOTAL_TURNS, limits.DIFF_LINES) == (3, 60, 1500)


def test_the_budget_defaults_to_ten_dollars_and_limits_for_takes_one():
    from harness.budget import DEFAULT_BUDGET_USD, MIN_SESSION_BUDGET_USD
    from harness.policy import Policy, Source
    pol = Policy(Source.DECLARED, "p" * 64, checks=())
    assert limits.Limits().budget_usd == DEFAULT_BUDGET_USD == 10.0 and MIN_SESSION_BUDGET_USD == 0.50
    assert limits.limits_for(pol).budget_usd == 10.0 and limits.limits_for(pol, 3.5).budget_usd == 3.5
