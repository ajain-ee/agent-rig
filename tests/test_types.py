import json

from harness.verdict.types import (
    CheckOutcome, Coverage, CoverageFile, EvidenceQuality, FeedbackItem, Finding,
    FindingKind, GateResult, GateStatus, RunState, Severity, TestResult, TestStatus,
    from_jsonable, to_jsonable,
)


def roundtrip(cls, obj):
    text = json.dumps(to_jsonable(obj))
    return from_jsonable(cls, json.loads(text))


def test_check_outcome_roundtrip():
    o = CheckOutcome(
        check_id="unit", exit_code=1, run_state=RunState.TIMED_OUT, duration=2.5,
        tests=(TestResult("a::b", TestStatus.SKIPPED, file="a.py", message="m", count=3, failed_count=1),),
        coverage=Coverage((CoverageFile("a.py", (1, 2), (3,), 0.66),)),
    )
    assert roundtrip(CheckOutcome, o) == o


def test_check_outcome_without_report_roundtrip():
    o = CheckOutcome(check_id="lint", exit_code=0)
    assert roundtrip(CheckOutcome, o) == o


def test_gate_result_roundtrip():
    r = GateResult(
        status=GateStatus.RED,
        findings=(Finding(FindingKind.FLAKY, Severity.NON_BLOCKING, False, ("t",), "flaky", "unit"),),
        failing_set=("a", "b"),
        evidence_quality={"unit": EvidenceQuality.PER_TEST},
        feedback=(FeedbackItem("scenario", True),),
        reason=None,
    )
    assert roundtrip(GateResult, r) == r
