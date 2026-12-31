"""Verdict engine: pure functions, no I/O (PRD §7 step 12, design D1-D11).

Pipeline: validate -> de-flake -> classify against baseline -> collect findings.
Rule 1 short-circuits; later rules accumulate and the worst outcome wins.

Failing-set keys:
  ``<test id>``            a failing test
  ``check:<id>``           a check failing as a whole (exit code, timeout)
  ``disappeared:<id>``     a retryable blocking finding (also ``skipped:``, ``secret:``)
"""

from __future__ import annotations

from fnmatch import fnmatchcase

from harness.verdict.types import (
    FAILING_STATUSES,
    CheckOutcome,
    CheckSpec,
    Evidence,
    EvidenceQuality,
    FeedbackItem,
    Finding,
    FindingKind,
    GateResult,
    GateStatus,
    RunState,
    Severity,
    TestResult,
    TestStatus,
)

_PASSING = (TestStatus.PASSED, TestStatus.XPASS)
_NOT_RUNNING = (TestStatus.SKIPPED, TestStatus.XFAIL)


def _check_key(check_id: str) -> str:
    return f"check:{check_id}"


def _failing_items(o: CheckOutcome) -> set[str]:
    """Failing test IDs, or ``check:<id>`` when the check fails as a whole."""
    key = _check_key(o.check_id)
    if o.run_state is RunState.TIMED_OUT:
        return {key}
    if o.tests is not None:
        failing = {t.id for t in o.tests if t.status in FAILING_STATUSES}
        if not failing and o.exit_code not in (0, None):
            failing.add(key)  # e.g. coverage threshold, crash after the report was written
        return failing
    return {key} if o.exit_code not in (0, None) else set()


# --- rule 1: validate ------------------------------------------------------

def _outcome_problems(label: str, o: CheckOutcome, *, timeout_ok: bool = True) -> list[str]:
    if o.run_state is RunState.SANDBOX_DIED:
        return [f"{o.check_id}: sandbox died during {label}"]
    if o.run_state is RunState.TIMED_OUT and timeout_ok:
        return []  # reports of a killed run are not expected
    if o.exit_code is None:
        return [f"{o.check_id}: no exit code from {label}"]
    if o.report_error:
        return [f"{label}: {o.report_error}"]
    return []


def _infra_reasons(ev: Evidence, rerun: dict[str, CheckOutcome]) -> list[str]:
    reasons: list[str] = []
    for spec in ev.specs:
        run = ev.run.get(spec.id)
        if run is None:
            reasons.append(f"{spec.id}: no run outcome")
            continue
        reasons += _outcome_problems("run", run)
        base = ev.baseline.get(spec.id)
        if base is not None:
            reasons += _outcome_problems("baseline", base)
            if base.run_state is RunState.TIMED_OUT and run.run_state is RunState.TIMED_OUT:
                reasons.append(f"{spec.id}: timed out at baseline too")
        if spec.id in rerun:
            reasons += _outcome_problems("re-run", rerun[spec.id])
        if spec.has_run_subset and spec.id in ev.subset:
            reasons += _outcome_problems("subset run", ev.subset[spec.id])
    return reasons


# --- helpers ---------------------------------------------------------------

def _covered(spec: CheckSpec, test: TestResult) -> bool:
    for pattern in spec.may_change:
        if fnmatchcase(test.id, pattern) or (test.file and fnmatchcase(test.file, pattern)):
            return True
    return False


def _passed_in(rerun: CheckOutcome | None, item: str, check_id: str) -> bool:
    if rerun is None or rerun.run_state is not RunState.EXITED:
        return False
    if item == _check_key(check_id):
        return rerun.exit_code == 0
    if rerun.tests is None:
        return False
    return any(t.id == item and t.status in _PASSING for t in rerun.tests)


def _has_collection_error(run: CheckOutcome, base_ids: set[str]) -> bool:
    """pytest reports a collection error as a new erroring testcase with an empty
    classname, so its ID has no ``::``."""
    return any(
        t.status is TestStatus.ERROR and "::" not in t.id and t.id not in base_ids
        for t in (run.tests or ())
    )


def _finding(kind, severity, retryable, subjects, message, check_id) -> Finding:
    return Finding(kind, severity, retryable, tuple(sorted(subjects)), message, check_id)


# --- public API ------------------------------------------------------------

def plan_reruns(ev: Evidence) -> tuple[str, ...]:
    """Checks with new failures, to be re-run once by the gate (rule 2).

    Returns nothing when the evidence is already an infra failure."""
    if _infra_reasons(ev, {}):
        return ()
    planned = []
    for spec in ev.specs:
        base = ev.baseline.get(spec.id)
        base_items = _failing_items(base) if base else set()
        if _failing_items(ev.run[spec.id]) - base_items:
            planned.append(spec.id)
    return tuple(planned)


def judge(ev: Evidence, rerun: dict[str, CheckOutcome] | None = None) -> GateResult:
    rerun = rerun or {}
    reasons = _infra_reasons(ev, rerun)
    if reasons:
        return GateResult(GateStatus.ESCALATE_INFRA, reason="; ".join(reasons))

    findings: list[Finding] = []
    failing: set[str] = set()
    excerpts: dict[str, str | None] = {}
    hidden_keys: set[str] = set()
    quality: dict[str, EvidenceQuality] = {}

    def fail(key: str, spec: CheckSpec, excerpt: str | None = None) -> None:
        failing.add(key)
        excerpts.setdefault(key, excerpt)
        if spec.hidden:
            hidden_keys.add(key)

    for spec in ev.specs:
        run = ev.run[spec.id]
        base = ev.baseline.get(spec.id)
        base_items = _failing_items(base) if base else set()
        messages = {t.id: t.message for t in (run.tests or ())}

        # rule 2: flake pass first
        items = _failing_items(run)
        flaky = {i for i in items if _passed_in(rerun.get(spec.id), i, spec.id)}
        items -= flaky
        if flaky:
            findings.append(_finding(
                FindingKind.FLAKY, Severity.NON_BLOCKING, False, flaky,
                f"{spec.id}: failed once, passed on re-run", spec.id))

        # rule 3: new failure vs baseline
        for item in items - base_items:
            fail(item, spec, messages.get(item))
        still = items & base_items
        if still and run.tests is None:
            findings.append(_finding(
                FindingKind.NOT_EVALUABLE, Severity.NON_BLOCKING, False, still,
                f"{spec.id}: red at baseline and now; exit code alone cannot show a new failure",
                spec.id))
        elif still:
            findings.append(_finding(
                FindingKind.BASELINE_STILL_FAILING, Severity.NON_BLOCKING, False, still,
                f"{spec.id}: already failing at baseline and still failing", spec.id))

        # degradation: no per-test report
        if run.tests is None:
            findings.append(_finding(
                FindingKind.PER_TEST_UNAVAILABLE, Severity.NON_BLOCKING, False, [spec.id],
                f"{spec.id}: per-test comparison unavailable (exit code only)", spec.id))
            quality[spec.id] = (EvidenceQuality.NONE if still else EvidenceQuality.EXIT_ONLY)
        else:
            quality[spec.id] = EvidenceQuality.PER_TEST
            if not run.tests:
                quality[spec.id] = EvidenceQuality.NONE
                findings.append(_finding(
                    FindingKind.ZERO_TESTS, Severity.NON_BLOCKING, False, [spec.id],
                    f"{spec.id}: check ran zero tests", spec.id))

        # rule 4: old tests against new code
        sub = ev.subset.get(spec.id) if spec.has_run_subset else None
        if sub is not None:
            sub_messages = {t.id: t.message for t in (sub.tests or ())}
            by_id = {t.id: t for t in (sub.tests or ())}
            for item in _failing_items(sub) - base_items:
                test = by_id.get(item)
                if test is not None and _covered(spec, test):
                    continue
                fail(item, spec, sub_messages.get(item))

        # rule 5: disappeared, skipped or xfail vs baseline
        if run.tests is not None and base is not None and base.tests is not None:
            run_by_id = {t.id: t for t in run.tests}
            base_ids = {t.id for t in base.tests}
            collection_error = _has_collection_error(run, base_ids)
            gone, skipped = [], []
            for bt in base.tests:
                if _covered(spec, bt):
                    continue
                now = run_by_id.get(bt.id)
                if now is None:
                    if not collection_error:
                        gone.append(bt.id)
                elif bt.status in _PASSING and now.status in _NOT_RUNNING:
                    skipped.append(bt.id)
            for kind, prefix, ids, text in (
                (FindingKind.DISAPPEARED_TEST, "disappeared", gone, "disappeared"),
                (FindingKind.SKIPPED_TEST, "skipped", skipped, "became skipped or xfail"),
            ):
                if ids:
                    findings.append(_finding(
                        kind, Severity.BLOCKING, True, ids,
                        f"{spec.id}: {len(ids)} test(s) {text} compared with baseline", spec.id))
                    for i in ids:
                        fail(f"{prefix}:{i}", spec, f"{text}: restore it or declare may_change")

    # rule 6: secrets (host-supplied descriptions, never the secret value)
    if ev.secrets:
        findings.append(_finding(
            FindingKind.SECRET, Severity.BLOCKING, True, ev.secrets,
            "secret detected in the patch; remove it", None))
        for s in ev.secrets:
            failing.add(f"secret:{s}")
            excerpts.setdefault(f"secret:{s}", "secret detected in the patch; remove it")

    if failing:
        status = GateStatus.RED
    elif not quality or all(q is EvidenceQuality.NONE for q in quality.values()):
        status = GateStatus.ESCALATE_NO_CHECKS
    else:
        status = GateStatus.GREEN

    feedback = tuple(
        FeedbackItem(k, k in hidden_keys, None if k in hidden_keys else excerpts.get(k))
        for k in sorted(failing)
    )
    return GateResult(
        status=status,
        findings=tuple(findings),
        failing_set=tuple(sorted(failing)),
        evidence_quality=quality,
        feedback=feedback,
        reason="no check produced any signal" if status is GateStatus.ESCALATE_NO_CHECKS else None,
    )
