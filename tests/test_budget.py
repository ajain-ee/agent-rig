"""Spec: budget-meter, the cost rule, the cap and the budget source (pure code)."""

import pytest

from harness.budget import (DEFAULT_BUDGET_USD, MIN_SESSION_BUDGET_USD, BudgetError, CostPoint, cap_for, remaining,
                            resolve_budget, session_costs, spent)
from harness.policy import PathPolicy, Policy, Source


def pts(*pairs):
    return [CostPoint(s, t) for s, t in pairs]


def policy(budget=None):
    paths = {"standard": PathPolicy(budget_usd=budget)} if budget is not None else {}
    return Policy(Source.DECLARED, "p" * 64, checks=(), paths=paths)


def test_one_chain_is_the_latest_total_not_the_sum():
    assert spent(pts(("a", 0.0418), ("a", 0.0444), ("a", 0.0469))) == pytest.approx(0.0469)


def test_two_chains_are_summed():
    assert spent(pts(("a", 0.04), ("a", 0.07), ("b", 0.02))) == pytest.approx(0.09)


def test_no_sessions_costs_nothing():
    assert spent([]) == 0.0


@pytest.mark.parametrize("bad", [None, "1.2", float("nan"), float("inf"), -1, True])
def test_an_unusable_cost_makes_the_spent_cost_unknown(bad):
    assert spent(pts(("a", 0.5), ("a", bad))) is None


def test_a_decreasing_total_never_lowers_the_cost():
    assert spent(pts(("a", 0.07), ("a", 0.05))) == pytest.approx(0.07)


def test_results_without_a_session_id_count_one_by_one():
    assert spent(pts((None, 0.1), (None, 0.2))) == pytest.approx(0.3)


def test_session_cost_is_the_difference_within_a_chain():
    costs = session_costs(pts(("a", 0.0418), ("a", 0.0444), ("b", 0.01), ("a", 0.0469)))
    assert costs == [pytest.approx(0.0418), pytest.approx(0.0026), pytest.approx(0.01), pytest.approx(0.0025)]


def test_session_cost_of_an_unusable_total_is_none():
    assert session_costs(pts(("a", None), ("a", 0.1))) == [None, pytest.approx(0.1)]


def test_remaining_and_cap():
    assert remaining(5.0, 1.2) == pytest.approx(3.8)
    assert remaining(5.0, None) is None
    assert cap_for(3.8) == 3.8 and cap_for(3.80009) == 3.8 and cap_for(0.50004) == 0.5


def test_budget_precedence_flag_then_policy_then_default():
    assert resolve_budget(2.0, policy(3)) == 2.0
    assert resolve_budget(None, policy(3)) == 3.0
    assert resolve_budget(None, policy()) == DEFAULT_BUDGET_USD


@pytest.mark.parametrize("value", [0, 0.1, 0.4, MIN_SESSION_BUDGET_USD, float("nan"), -2, True])
def test_a_budget_not_above_the_floor_is_refused(value):
    with pytest.raises(BudgetError):
        resolve_budget(value, policy())


def test_the_error_names_where_the_value_came_from():
    with pytest.raises(BudgetError) as flag:
        resolve_budget(0.1, policy())
    with pytest.raises(BudgetError) as pol:
        resolve_budget(None, policy(0))
    assert (flag.value.source, pol.value.source) == ("flag", "policy")
