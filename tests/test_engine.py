import copy
import json
from pathlib import Path

from harness.verdict.engine import judge, plan_reruns
from harness.verdict.outcome import build_outcome
from harness.verdict.types import (
    CheckOutcome, CheckSpec, Evidence, EvidenceQuality, FindingKind, GateStatus,
    RunState, Severity, TestResult, TestStatus, UnstableTest, to_jsonable,
)

FIX = Path(__file__).parent / "fixtures" / "pytest"
P, F, E, S = TestStatus.PASSED, TestStatus.FAILED, TestStatus.ERROR, TestStatus.SKIPPED


def out(cid="unit", tests=None, exit_code=None, state=RunState.EXITED, report_error=None, *,
        counts=None, failed=None, unstable=(), missing=False):
    """tests: dict id -> status, or None for an exit-code-only check.
    counts / failed: dict id -> instances / failed instances. unstable: ids unstable at baseline."""
    results = None
    if tests is not None:
        results = tuple(TestResult(i, s, message=f"assertion text for {i}", count=(counts or {}).get(i, 1),
                                   failed_count=(failed or {}).get(i, -1)) for i, s in tests.items())
    if exit_code is None:
        bad = tests is not None and any(s in (F, E) for s in tests.values())
        exit_code = 1 if bad else 0
    return CheckOutcome(cid, exit_code, state, 1.0, results, None, report_error, missing,
                        tuple(UnstableTest(i, ("passed", "failed")) for i in unstable))


def ev(run, baseline=None, *, specs=None, subset=None, secrets=()):
    run = run if isinstance(run, dict) else {run.check_id: run}
    baseline = baseline if isinstance(baseline, dict) else ({baseline.check_id: baseline} if baseline else {})
    specs = specs or tuple(CheckSpec(i, junit=f"{i}.xml") for i in run)
    subset = subset if isinstance(subset, dict) else ({subset.check_id: subset} if subset else {})
    return Evidence(tuple(specs), baseline, run, subset, tuple(secrets))


def kinds(result):
    return {f.kind for f in result.findings}


BASE = out(tests={"a": P, "b": P, "c": F})


# ---- rule 1 --------------------------------------------------------------

def test_missing_declared_report_with_exit_zero_is_infra():
    spec = CheckSpec("unit", junit="unit.xml")
    run = build_outcome(spec, exit_code=0, junit=None)
    r = judge(ev(run, BASE, specs=(spec,)))
    assert r.status is GateStatus.ESCALATE_INFRA and "unit" in r.reason


def test_unparseable_report_is_infra():
    spec = CheckSpec("unit", junit="unit.xml")
    run = build_outcome(spec, exit_code=0, junit=b"<testsuite")
    assert judge(ev(run, BASE, specs=(spec,))).status is GateStatus.ESCALATE_INFRA


def test_sandbox_died_is_infra():
    r = judge(ev(out(tests={"a": P}, state=RunState.SANDBOX_DIED), BASE))
    assert r.status is GateStatus.ESCALATE_INFRA


def test_missing_exit_code_is_infra():
    run = CheckOutcome("unit", None, RunState.EXITED, tests=())
    assert judge(ev(run, BASE)).status is GateStatus.ESCALATE_INFRA


def test_missing_run_outcome_is_infra():
    spec = CheckSpec("unit", junit="unit.xml")
    assert judge(Evidence((spec,), {}, {})).status is GateStatus.ESCALATE_INFRA


# ---- rule order ----------------------------------------------------------

def test_infra_beats_new_failure():
    spec_u, spec_l = CheckSpec("unit", junit="u.xml"), CheckSpec("lint")
    run = {"unit": out(tests={"a": F, "b": P, "c": F}),
           "lint": CheckOutcome("lint", None, RunState.EXITED)}
    r = judge(ev(run, {"unit": BASE}, specs=(spec_u, spec_l)))
    assert r.status is GateStatus.ESCALATE_INFRA


def test_flaky_beats_new_failure():
    run = out(tests={"a": F, "b": P, "c": F})
    rerun = {"unit": out(tests={"a": P, "b": P, "c": F})}
    r = judge(ev(run, BASE), rerun)
    assert r.status is GateStatus.GREEN
    assert FindingKind.FLAKY in kinds(r)


def test_rule4_and_rule5_accumulate():
    spec = CheckSpec("unit", junit="u.xml", has_run_subset=True)
    run = out(tests={"b": P, "c": F})  # "a" deleted
    sub = out(tests={"a": F})
    r = judge(ev(run, BASE, specs=(spec,), subset=sub))
    assert "a" in r.failing_set and "disappeared:unit" in r.failing_set
    assert FindingKind.DISAPPEARED_TEST in kinds(r)


# ---- rule 2: flake -------------------------------------------------------

def test_plan_reruns_only_checks_with_new_failures():
    specs = (CheckSpec("unit", junit="u.xml"), CheckSpec("int", junit="i.xml"), CheckSpec("old", junit="o.xml"))
    run = {"unit": out("unit", {"a": F, "b": P, "c": F}), "int": out("int", {"x": P}),
           "old": out("old", {"z": F})}
    base = {"unit": BASE, "int": out("int", {"x": P}), "old": out("old", {"z": F})}
    assert plan_reruns(ev(run, base, specs=specs)) == ("unit",)


def test_plan_reruns_empty_on_infra():
    run = out(tests={"a": P}, state=RunState.SANDBOX_DIED)
    assert plan_reruns(ev(run, BASE)) == ()


def test_rerun_still_failing_is_red():
    run = out(tests={"a": F, "b": P, "c": F})
    r = judge(ev(run, BASE), {"unit": out(tests={"a": F, "b": P, "c": F})})
    assert r.status is GateStatus.RED and r.failing_set == ("a",)


def test_rerun_report_missing_is_infra():
    spec = CheckSpec("unit", junit="unit.xml")
    run = out(tests={"a": F, "b": P, "c": F})
    bad = build_outcome(spec, exit_code=1, junit=None)
    assert judge(ev(run, BASE, specs=(spec,)), {"unit": bad}).status is GateStatus.ESCALATE_INFRA


def test_flaky_not_in_failing_set():
    run = out(tests={"a": F, "b": F, "c": F})
    rerun = {"unit": out(tests={"a": P, "b": F, "c": F})}
    r = judge(ev(run, BASE), rerun)
    assert r.failing_set == ("b",)


# ---- rule 3 --------------------------------------------------------------

def test_previously_passing_test_fails_is_red():
    r = judge(ev(out(tests={"a": F, "b": P, "c": F}), BASE))
    assert r.status is GateStatus.RED and r.failing_set == ("a",)


def test_new_failing_test_is_red():
    r = judge(ev(out(tests={"a": P, "b": P, "c": F, "d": F}), BASE))
    assert r.failing_set == ("d",)


def test_baseline_failure_is_excluded_but_reported():
    r = judge(ev(out(tests={"a": P, "b": P, "c": F}), BASE))
    assert r.status is GateStatus.GREEN
    (f,) = [f for f in r.findings if f.kind is FindingKind.BASELINE_STILL_FAILING]
    assert f.subjects == ("c",) and f.severity is Severity.NON_BLOCKING


def test_nonzero_exit_with_all_tests_passing_is_red():
    run = out(tests={"a": P, "b": P, "c": P}, exit_code=1)  # e.g. coverage threshold
    r = judge(ev(run, BASE))
    assert r.status is GateStatus.RED and r.failing_set == ("check:unit",)


def test_nonzero_exit_with_all_tests_passing_at_baseline_too_is_not_new():
    base = out(tests={"a": P}, exit_code=1)
    r = judge(ev(out(tests={"a": P}, exit_code=1), base))
    assert r.status is GateStatus.GREEN


# ---- rule 4 --------------------------------------------------------------

def _sub_spec(may=()):
    return CheckSpec("unit", junit="u.xml", has_run_subset=True, may_change=tuple(may))


def test_old_test_fails_on_new_code_is_red():
    r = judge(ev(out(tests={"a": P, "b": P, "c": F}), BASE, specs=(_sub_spec(),),
                 subset=out(tests={"b": F})))
    assert r.status is GateStatus.RED and r.failing_set == ("b",)


def test_rule4_skipped_without_run_subset():
    spec = CheckSpec("unit", junit="u.xml")
    r = judge(ev(out(tests={"a": P, "b": P, "c": F}), BASE, specs=(spec,), subset=out(tests={"b": F})))
    assert r.status is GateStatus.GREEN


def test_old_test_covered_by_may_change_is_not_red_nor_repeated_by_rule5():
    run = out(tests={"a": P, "c": F})  # "b" deleted on purpose
    r = judge(ev(run, BASE, specs=(_sub_spec(["b"]),), subset=out(tests={"b": F})))
    assert r.status is GateStatus.GREEN
    assert FindingKind.DISAPPEARED_TEST not in kinds(r)


def test_old_test_already_failing_at_baseline_is_not_red():
    r = judge(ev(out(tests={"a": P, "b": P, "c": F}), BASE, specs=(_sub_spec(),),
                 subset=out(tests={"c": F})))
    assert r.status is GateStatus.GREEN


def test_old_tests_hang_is_red():
    sub = out(tests=None, state=RunState.TIMED_OUT)
    r = judge(ev(out(tests={"a": P, "b": P, "c": F}), BASE, specs=(_sub_spec(),), subset=sub))
    assert r.failing_set == ("check:unit",)


# ---- rule 5 --------------------------------------------------------------

def test_deleted_test_is_blocking_retryable_and_red():
    r = judge(ev(out(tests={"a": P, "c": F}), BASE))
    (f,) = [f for f in r.findings if f.kind is FindingKind.DISAPPEARED_TEST]
    assert f.severity is Severity.BLOCKING and f.retryable and f.subjects == ("b",)
    assert r.status is GateStatus.RED and r.failing_set == ("disappeared:unit",)


def test_passing_test_becoming_skipped_is_blocking():
    r = judge(ev(out(tests={"a": S, "b": S, "c": F}), BASE))
    (f,) = [f for f in r.findings if f.kind is FindingKind.SKIPPED_TEST]
    assert f.subjects == ("a", "b") and f.retryable


def test_deleted_test_covered_by_may_change():
    spec = CheckSpec("unit", junit="u.xml", may_change=("b",))
    r = judge(ev(out(tests={"a": P, "c": F}), BASE, specs=(spec,)))
    assert r.status is GateStatus.GREEN


def test_collection_error_is_not_special_cased():
    run = build_outcome(CheckSpec("unit", junit="u.xml"), exit_code=2,
                        junit=(FIX / "collection_error.xml").read_bytes())
    r = judge(ev(run, BASE, specs=(CheckSpec("unit", junit="u.xml"),)))
    assert r.status is GateStatus.RED
    (f,) = [f for f in r.findings if f.kind is FindingKind.DISAPPEARED_TEST]
    assert f.subjects == ("a", "b", "c") and "3 test instance(s)" in f.message      # one finding, a count
    assert r.failing_set == ("disappeared:unit", "test_broken")


# ---- rule 6 --------------------------------------------------------------

def test_secret_is_blocking_retryable():
    r = judge(ev(out(tests={"a": P, "b": P, "c": F}), BASE, secrets=["aws-key at src/a.py:12"]))
    (f,) = [f for f in r.findings if f.kind is FindingKind.SECRET]
    assert f.severity is Severity.BLOCKING and f.retryable
    assert r.status is GateStatus.RED and r.failing_set == ("secret:aws-key at src/a.py:12",)


# ---- degradation ---------------------------------------------------------

LINT = CheckSpec("lint")


def test_exit_only_newly_failing_is_red_with_unavailable_finding():
    r = judge(ev(out("lint", None, 1), out("lint", None, 0), specs=(LINT,)))
    assert r.status is GateStatus.RED and r.failing_set == ("check:lint",)
    assert FindingKind.PER_TEST_UNAVAILABLE in kinds(r)


def test_exit_only_green_still_reports_unavailable():
    r = judge(ev(out("lint", None, 0), out("lint", None, 0), specs=(LINT,)))
    assert r.status is GateStatus.GREEN
    assert r.evidence_quality == {"lint": EvidenceQuality.EXIT_ONLY}
    assert FindingKind.PER_TEST_UNAVAILABLE in kinds(r)


def test_exit_only_red_both_times_not_evaluable():
    r = judge(ev(out("lint", None, 1), out("lint", None, 1), specs=(LINT,)))
    assert r.status is GateStatus.ESCALATE_NO_CHECKS
    assert FindingKind.NOT_EVALUABLE in kinds(r)
    assert r.evidence_quality == {"lint": EvidenceQuality.NONE}


def test_exit_only_red_both_times_with_other_signal_stays_green():
    specs = (LINT, CheckSpec("unit", junit="u.xml"))
    run = {"lint": out("lint", None, 1), "unit": out("unit", {"a": P})}
    base = {"lint": out("lint", None, 1), "unit": out("unit", {"a": P})}
    assert judge(ev(run, base, specs=specs)).status is GateStatus.GREEN


# ---- timeouts ------------------------------------------------------------

def test_new_hang_is_red_not_infra():
    run = out(tests=None, state=RunState.TIMED_OUT, exit_code=None)
    r = judge(ev(run, BASE))
    assert r.status is GateStatus.RED and r.failing_set == ("check:unit",)


def test_timeout_at_baseline_too_is_infra():
    t = out(tests=None, state=RunState.TIMED_OUT, exit_code=None)
    assert judge(ev(t, t)).status is GateStatus.ESCALATE_INFRA


# ---- vacuous pass --------------------------------------------------------

def test_zero_tests_with_zero_baseline_is_finding_and_no_checks():
    r = judge(ev(out(tests={}), out(tests={})))
    assert FindingKind.ZERO_TESTS in kinds(r)
    assert r.status is GateStatus.ESCALATE_NO_CHECKS


def test_zero_tests_alongside_other_signal_is_green():
    specs = (LINT, CheckSpec("unit", junit="u.xml"))
    run = {"lint": out("lint", None, 0), "unit": out("unit", {})}
    base = {"lint": out("lint", None, 0), "unit": out("unit", {})}
    r = judge(ev(run, base, specs=specs))
    assert r.status is GateStatus.GREEN and FindingKind.ZERO_TESTS in kinds(r)


def test_no_checks_at_all():
    assert judge(Evidence((), {}, {})).status is GateStatus.ESCALATE_NO_CHECKS


def test_all_tests_gone_is_a_broken_check_not_vacuous():
    r = judge(ev(out(tests={}), BASE))
    assert r.status is GateStatus.RED
    assert r.failing_set == ("check:unit",) and FindingKind.CHECK_BROKEN in kinds(r)


# ---- output --------------------------------------------------------------

def test_failing_set_is_order_independent():
    r1 = judge(ev(out(tests={"x": F, "y": F, "a": P, "b": P, "c": F}), BASE))
    r2 = judge(ev(out(tests={"y": F, "x": F, "b": P, "a": P, "c": F}), BASE))
    assert r1.failing_set == r2.failing_set == ("x", "y")


def test_evidence_quality_per_test():
    r = judge(ev(out(tests={"a": P, "b": P, "c": F}), BASE))
    assert r.evidence_quality == {"unit": EvidenceQuality.PER_TEST}


def test_declared_failure_feedback_has_excerpt():
    r = judge(ev(out(tests={"a": F, "b": P, "c": F}), BASE))
    (item,) = r.feedback
    assert item.subject == "a" and not item.hidden and "assertion text for a" in item.excerpt


def test_hidden_failure_feedback_is_name_only():
    spec = CheckSpec("hidden-1", junit="h.xml", hidden=True)
    base = out("hidden-1", {"scenario login works": P})
    run = out("hidden-1", {"scenario login works": F})
    r = judge(ev(run, base, specs=(spec,)))
    (item,) = r.feedback
    assert item.hidden and item.excerpt is None and item.subject == "scenario login works"
    blob = json.dumps(to_jsonable(r))
    assert "assertion text" not in blob


def test_hidden_deleted_scenario_feedback_is_name_only():
    spec = CheckSpec("hidden-1", junit="h.xml", hidden=True)
    base = out("hidden-1", {"scenario x": P})
    r = judge(ev(out("hidden-1", {"scenario y": P}), base, specs=(spec,)))
    assert all(i.excerpt is None for i in r.feedback if i.hidden)


def test_judge_is_deterministic_and_does_not_mutate_input():
    e = ev(out(tests={"a": F, "b": P, "c": F}), BASE)
    before = copy.deepcopy(e)
    assert judge(e) == judge(e)
    assert e == before


# ---- real pytest output, end to end --------------------------------------

def test_real_pytest_baseline_vs_same_run():
    spec = CheckSpec("unit", junit="basic.xml")
    data = (FIX / "basic.xml").read_bytes()
    base = build_outcome(spec, exit_code=1, junit=data)
    run = build_outcome(spec, exit_code=1, junit=data)
    r = judge(ev(run, base, specs=(spec,)))
    assert r.status is GateStatus.GREEN
    (f,) = [f for f in r.findings if f.kind is FindingKind.BASELINE_STILL_FAILING]
    assert set(f.subjects) == {"test_basic::test_fail", "test_basic::test_error",
                               "test_basic::test_xpass_strict"}


def test_real_pytest_all_pass_then_collection_break():
    spec = CheckSpec("unit", junit="u.xml")
    base = build_outcome(spec, exit_code=0, junit=(FIX / "all_pass.xml").read_bytes())
    run = build_outcome(spec, exit_code=2, junit=(FIX / "collection_error.xml").read_bytes())
    r = judge(ev(run, base, specs=(spec,)))
    assert r.status is GateStatus.RED and r.failing_set == ("disappeared:unit", "test_broken")


def test_real_pytest_empty_report_is_zero_tests():
    spec = CheckSpec("unit", junit="u.xml")
    run = build_outcome(spec, exit_code=0, junit=(FIX / "empty.xml").read_bytes())
    r = judge(ev(run, None, specs=(spec,)))
    assert r.status is GateStatus.ESCALATE_NO_CHECKS and FindingKind.ZERO_TESTS in kinds(r)


# ---- S11: stable set, counts, broken check, neutral guards -----------------------------------

def test_unstable_test_failing_in_the_candidate_is_not_judged_but_listed():
    r = judge(ev(out(tests={**STABLE, "u": F}), base_with_unstable()))
    assert r.status is GateStatus.GREEN
    (f,) = [f for f in r.findings if f.kind is FindingKind.UNSTABLE_TESTS]
    assert f.subjects == ("u",) and f.severity is Severity.NON_BLOCKING and not f.retryable


STABLE = {f"s{i}": P for i in range(10)} | {"c": F}


def base_with_unstable():
    return out(tests=STABLE, unstable=("u",))


def test_unstable_finding_is_reported_on_every_run_even_when_all_is_well():
    r = judge(ev(out(tests=STABLE), base_with_unstable()))
    assert r.status is GateStatus.GREEN and FindingKind.UNSTABLE_TESTS in kinds(r)


def test_unstable_test_vanishing_is_not_disappeared():
    r = judge(ev(out(tests=STABLE), base_with_unstable()))
    assert FindingKind.DISAPPEARED_TEST not in kinds(r)


def test_unstable_only_failure_with_nonzero_exit_is_not_a_check_failure():
    r = judge(ev(out(tests={**STABLE, "u": F}, exit_code=1), base_with_unstable()))
    assert r.status is GateStatus.GREEN


def test_baseline_over_the_threshold_escalates_unstable():
    base = out(tests={"a": P}, unstable=("u1", "u2"))                   # 2 of 3 unstable
    r = judge(ev(out(tests={"a": P}), base))
    assert r.status is GateStatus.ESCALATE_UNSTABLE and "unit" in r.reason and "u1" in r.reason


def test_a_threshold_override_lets_the_same_baseline_through():
    from harness.verdict.types import Stability
    spec = CheckSpec("unit", junit="u.xml", stability=Stability(unstable_threshold=0.9))
    base = out(tests={"a": P}, unstable=("u1", "u2"))
    assert judge(ev(out(tests={"a": P}), base, specs=(spec,))).status is GateStatus.GREEN


def test_twin_instance_fails_is_red():
    base = out(tests={"t": F}, counts={"t": 2}, failed={"t": 1})
    run = out(tests={"t": F}, counts={"t": 2}, failed={"t": 2})
    r = judge(ev(run, base))
    assert r.status is GateStatus.RED and r.failing_set == ("t",)


def test_same_failed_count_as_baseline_is_not_new():
    base = out(tests={"t": F}, counts={"t": 2}, failed={"t": 1})
    assert judge(ev(out(tests={"t": F}, counts={"t": 2}, failed={"t": 1}), base)).status is GateStatus.GREEN


def test_new_test_that_fails_is_red():
    r = judge(ev(out(tests={"a": P, "b": P, "c": F, "fresh": F}), BASE))
    assert r.failing_set == ("fresh",)


def test_lost_instance_is_disappeared():
    base = out(tests={"t": P}, counts={"t": 3})
    r = judge(ev(out(tests={"t": P}, counts={"t": 2}), base))
    (f,) = [f for f in r.findings if f.kind is FindingKind.DISAPPEARED_TEST]
    assert f.subjects == ("t",) and "1 test instance(s)" in f.message and r.status is GateStatus.RED


def test_whole_package_vanishing_is_one_finding_with_count_and_sample_next_to_the_new_failure():
    base = out(tests={f"pkg::t{i}": P for i in range(200)} | {"keep": P})
    run = out(tests={"keep": P, "TestMain": F})
    r = judge(ev(run, base))
    found = [f for f in r.findings if f.kind is FindingKind.DISAPPEARED_TEST]
    assert len(found) == 1 and "200 test instance(s)" in found[0].message and "and 195 more" in found[0].message
    assert r.failing_set == ("TestMain", "disappeared:unit")


def test_compile_error_no_report_is_a_broken_check_not_infra():
    spec = CheckSpec("unit", junit="unit.xml")
    run = build_outcome(spec, exit_code=101, junit=None)
    r = judge(ev(run, BASE, specs=(spec,)))
    assert r.status is GateStatus.RED and r.failing_set == ("check:unit",)
    (f,) = [f for f in r.findings if f.kind is FindingKind.CHECK_BROKEN]
    assert f.severity is Severity.BLOCKING and f.retryable and "101" in f.message


def test_report_with_zero_tests_after_a_real_baseline_is_broken():
    r = judge(ev(out(tests={}, exit_code=0), BASE))
    assert r.failing_set == ("check:unit",)


def test_exit_zero_with_no_report_is_infra():
    spec = CheckSpec("unit", junit="unit.xml")
    run = build_outcome(spec, exit_code=0, junit=None)
    r = judge(ev(run, BASE, specs=(spec,)))
    assert r.status is GateStatus.ESCALATE_INFRA and "unit" in r.reason


def test_missing_baseline_report_is_infra_even_with_a_broken_candidate():
    spec = CheckSpec("unit", junit="unit.xml")
    base = build_outcome(spec, exit_code=0, junit=None)
    run = build_outcome(spec, exit_code=101, junit=None)
    assert judge(ev(run, base, specs=(spec,))).status is GateStatus.ESCALATE_INFRA


def test_no_report_and_nonzero_exit_with_an_empty_baseline_stays_infra():
    spec = CheckSpec("unit", junit="unit.xml")
    base = out(tests={})
    run = build_outcome(spec, exit_code=1, junit=None)
    assert judge(ev(run, base, specs=(spec,))).status is GateStatus.ESCALATE_INFRA


def test_broken_check_is_not_re_run():
    spec = CheckSpec("unit", junit="unit.xml")
    run = build_outcome(spec, exit_code=101, junit=None)
    assert plan_reruns(ev(run, BASE, specs=(spec,))) == ()


def test_unstable_baseline_plans_no_reruns():
    base = out(tests={"a": P}, unstable=("u1", "u2"))
    assert plan_reruns(ev(out(tests={"a": F}), base)) == ()


def test_unparseable_candidate_report_is_still_infra():
    spec = CheckSpec("unit", junit="unit.xml")
    run = build_outcome(spec, exit_code=1, junit=b"<testsuite")
    assert judge(ev(run, BASE, specs=(spec,))).status is GateStatus.ESCALATE_INFRA


def test_fast_real_suite_is_not_flagged():
    run = CheckOutcome("unit", 0, RunState.EXITED, 1.3, tuple(TestResult(f"t{i}", P) for i in range(1366)))
    r = judge(ev(run, run))
    assert r.status is GateStatus.GREEN and not kinds(r) & {FindingKind.ZERO_TESTS, FindingKind.NO_OP_CHECK}


def test_noop_command_is_a_finding_and_no_signal():
    from harness.verdict.engine import is_noop_command
    assert all(is_noop_command(c) for c in ("true", ":", "echo done", "exit 0", "true && exit 0"))
    assert not any(is_noop_command(c) for c in ("pytest", "go test ./...", "echo x && pytest", ""))
    spec = CheckSpec("lint")
    e = Evidence((spec,), {"lint": out("lint", None, 0)}, {"lint": out("lint", None, 0)}, noop_checks=("lint",))
    r = judge(e)
    assert FindingKind.NO_OP_CHECK in kinds(r) and r.status is GateStatus.ESCALATE_NO_CHECKS


def test_nothing_left_after_noop_and_zero_test_checks():
    specs = (CheckSpec("lint"), CheckSpec("unit", junit="u.xml"))
    run = {"lint": out("lint", None, 0), "unit": out("unit", {})}
    base = {"lint": out("lint", None, 0), "unit": out("unit", {})}
    r = judge(Evidence(specs, base, run, noop_checks=("lint",)))
    assert r.status is GateStatus.ESCALATE_NO_CHECKS


def test_golden_caddy_random_id_never_disappears():
    """Three real baselines, then a fourth identical run through the whole probe and the engine."""
    from harness.parsers.junit import parse_junit
    from harness.verdict.stability import stable_set
    fix = Path(__file__).parent / "fixtures" / "go"
    runs = [parse_junit((fix / f"base{i}.xml").read_bytes()) for i in (1, 2, 3)]
    ss = stable_set(runs[:2])
    base = CheckOutcome("unit", 1, RunState.EXITED, 1.0, ss.stable, None, None, False, ss.unstable)
    cand = CheckOutcome("unit", 1, RunState.EXITED, 1.0, runs[2])
    r = judge(ev(cand, base, specs=(CheckSpec("unit", junit="unit.xml"),)))
    assert FindingKind.DISAPPEARED_TEST not in kinds(r)
