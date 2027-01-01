"""Verdict engine: pure functions, no I/O (PRD §7 step 12; S11 neutral evidence).

Pipeline: validate -> unstable baseline -> de-flake -> restrict to the stable set -> classify against
baseline -> collect findings. Rule 1 short-circuits; later rules accumulate and the worst outcome wins.
Nothing here depends on the test runner: only ids, four statuses, occurrence counts and exit codes.

Failing-set keys:
  ``<test id>``            a failing test
  ``check:<id>``           a check failing as a whole (exit code, timeout, broken)
  ``disappeared:<check>``  lost tests of a check (also ``skipped:``); retryable
  ``secret:<desc>``        a secret in the patch
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase

from harness.verdict.stability import unstable_reason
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

SAMPLE = 5                   # ids named in a message
SUBJECT_LIMIT = 50           # ids kept in a finding


def is_noop_command(command: str) -> bool:
    """A command made only of no-op words (``true``, ``:``, ``echo ...``, ``exit 0``), joined by ``;``, ``&&`` or ``||``."""
    parts = [p.strip() for p in re.split(r"&&|\|\||;|\n", command) if p.strip()]
    if not parts:
        return False
    for part in parts:
        if re.fullmatch(r"exit\s+0", part) or part.split(None, 1)[0] in ("true", ":", "echo"):
            continue
        return False
    return True


def _check_key(check_id: str) -> str:
    return f"check:{check_id}"


def _had_tests(base: CheckOutcome | None) -> bool:
    return base is not None and bool(base.tests or base.unstable)


def _broken(spec: CheckSpec, base: CheckOutcome | None, run: CheckOutcome) -> str | None:
    """Neutral fact: the check had tests at baseline and now has no usable report (spec: check-integrity)."""
    if run.run_state is not RunState.EXITED or not _had_tests(base) or spec.junit is None:
        return None
    total = len(base.tests or ()) + len(base.unstable)  # type: ignore[union-attr]
    if run.report_missing and run.exit_code not in (0, None):
        return f"{spec.id}: exited {run.exit_code} and wrote no report; it had {total} test(s) at baseline"
    if run.tests is not None and not run.tests:
        return f"{spec.id}: the report holds no tests; it had {total} test(s) at baseline"
    return None


def _failing_ids(tests) -> dict[str, int]:
    return {t.id: t.failed_count for t in tests if t.status in FAILING_STATUSES}  # type: ignore[misc]


@dataclass(frozen=True)
class _Class:
    items: frozenset[str]          # failing keys of the run, unstable tests excluded
    base_items: frozenset[str]
    new: frozenset[str]            # failing keys not explained by the baseline
    still: frozenset[str]


def _classify(spec: CheckSpec, run: CheckOutcome, base: CheckOutcome | None) -> _Class:
    key = _check_key(spec.id)
    unstable = {u.id for u in base.unstable} if base is not None else set()
    run_failed: dict[str, int] = {}
    if run.run_state is RunState.TIMED_OUT:
        items = {key}
    elif run.tests is not None:
        every = _failing_ids(run.tests)
        run_failed = {i: n for i, n in every.items() if i not in unstable}
        items = set(run_failed)
        if not every and run.exit_code not in (0, None):
            items.add(key)         # e.g. coverage threshold, crash after the report was written
    else:
        items = {key} if run.exit_code not in (0, None) else set()

    base_failed: dict[str, int] = {}
    base_items: set[str] = set()
    if base is not None:
        if base.run_state is RunState.TIMED_OUT:
            base_items = {key}
        elif base.tests is not None:
            base_failed = _failing_ids(base.tests)
            base_items = set(base_failed)
            if not base_failed and base.exit_code not in (0, None):
                base_items.add(key)
        elif base.exit_code not in (0, None):
            base_items = {key}
    rose = {i for i in items & set(base_failed) if run_failed.get(i, 0) > base_failed[i]}
    new = (items - base_items) | rose
    still = (items & base_items) - rose
    return _Class(frozenset(items), frozenset(base_items), frozenset(new), frozenset(still))


# --- rule 1: validate ------------------------------------------------------

def _outcome_problems(label: str, o: CheckOutcome, *, timeout_ok: bool = True,
                      broken_ok: bool = False) -> list[str]:
    if o.run_state is RunState.SANDBOX_DIED:
        return [f"{o.check_id}: sandbox died during {label}"]
    if o.run_state is RunState.TIMED_OUT and timeout_ok:
        return []  # reports of a killed run are not expected
    if o.exit_code is None:
        return [f"{o.check_id}: no exit code from {label}"]
    if o.report_error:
        if broken_ok and o.report_missing and o.exit_code != 0:
            return []  # a broken check, judged by the rules below
        return [f"{label}: {o.report_error}"]
    return []


def _infra_reasons(ev: Evidence, rerun: dict[str, CheckOutcome]) -> list[str]:
    reasons: list[str] = []
    for spec in ev.specs:
        run = ev.run.get(spec.id)
        if run is None:
            reasons.append(f"{spec.id}: no run outcome")
            continue
        base = ev.baseline.get(spec.id)
        reasons += _outcome_problems("run", run, broken_ok=_had_tests(base))
        if base is not None:
            reasons += _outcome_problems("baseline", base)
            if base.run_state is RunState.TIMED_OUT and run.run_state is RunState.TIMED_OUT:
                reasons.append(f"{spec.id}: timed out at baseline too")
        if spec.id in rerun:
            reasons += _outcome_problems("re-run", rerun[spec.id])
        if spec.has_run_subset and spec.id in ev.subset:
            reasons += _outcome_problems("subset run", ev.subset[spec.id])
    return reasons


def _unstable_reasons(ev: Evidence) -> list[str]:
    out: list[str] = []
    for spec in ev.specs:
        base = ev.baseline.get(spec.id)
        if base is None or not base.unstable:
            continue
        total = len(base.tests or ()) + len(base.unstable)
        text = unstable_reason(spec.id, len(base.unstable) / total, base.unstable, total,
                               spec.stability.unstable_threshold)
        if text:
            out.append(text)
    return out


# --- helpers ---------------------------------------------------------------

def _covered(spec: CheckSpec, test: TestResult) -> bool:
    for pattern in spec.may_change:
        if fnmatchcase(test.id, pattern) or (test.file and fnmatchcase(test.file, pattern)):
            return True
    return False


def _passed_in(rerun: CheckOutcome | None, item: str, check_id: str, base_failed: int) -> bool:
    if rerun is None or rerun.run_state is not RunState.EXITED:
        return False
    if item == _check_key(check_id):
        return rerun.exit_code == 0
    if rerun.tests is None:
        return False
    return any(t.id == item and t.failed_count <= base_failed for t in rerun.tests)


def _finding(kind, severity, retryable, subjects, message, check_id) -> Finding:
    return Finding(kind, severity, retryable, tuple(sorted(subjects))[:SUBJECT_LIMIT], message, check_id)


def _sample(ids) -> str:
    ids = sorted(ids)
    more = f" and {len(ids) - SAMPLE} more" if len(ids) > SAMPLE else ""
    return ", ".join(ids[:SAMPLE]) + more


# --- public API ------------------------------------------------------------

def plan_reruns(ev: Evidence) -> tuple[str, ...]:
    """Checks with new failures, to be re-run once by the gate (rule 2).

    Returns nothing when the evidence is already an infra failure or the baseline is unstable.
    A broken check is not re-run: nothing in its evidence could be flaky."""
    if _infra_reasons(ev, {}) or _unstable_reasons(ev):
        return ()
    planned = []
    for spec in ev.specs:
        base = ev.baseline.get(spec.id)
        run = ev.run[spec.id]
        if _broken(spec, base, run):
            continue
        if _classify(spec, run, base).new:
            planned.append(spec.id)
    return tuple(planned)


def judge(ev: Evidence, rerun: dict[str, CheckOutcome] | None = None) -> GateResult:
    rerun = rerun or {}
    reasons = _infra_reasons(ev, rerun)
    if reasons:
        return GateResult(GateStatus.ESCALATE_INFRA, reason="; ".join(reasons))
    flippy = _unstable_reasons(ev)
    if flippy:
        return GateResult(GateStatus.ESCALATE_UNSTABLE, reason="; ".join(flippy))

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

        # unstable baseline tests: never judged, always listed
        if base is not None and base.unstable:
            names = [u.id for u in base.unstable]
            findings.append(_finding(
                FindingKind.UNSTABLE_TESTS, Severity.NON_BLOCKING, False, names,
                f"{spec.id}: {len(names)} test(s) were unstable at baseline and are not judged: {_sample(names)}",
                spec.id))

        # a check that does nothing proves nothing
        if spec.id in ev.noop_checks:
            findings.append(_finding(
                FindingKind.NO_OP_CHECK, Severity.NON_BLOCKING, False, [spec.id],
                f"{spec.id}: the command does nothing, so the check proves nothing", spec.id))

        # broken check: neutral, red, retryable
        broken = _broken(spec, base, run)
        if broken:
            findings.append(_finding(FindingKind.CHECK_BROKEN, Severity.BLOCKING, True, [spec.id], broken,
                                     spec.id))
            fail(_check_key(spec.id), spec, broken + "; fix the build or the test run")
            quality[spec.id] = EvidenceQuality.NONE
            continue

        cls = _classify(spec, run, base)
        messages = {t.id: t.message for t in (run.tests or ())}
        base_failed = _failing_ids(base.tests) if base is not None and base.tests is not None else {}

        # rule 2: flake pass first
        flaky = {i for i in cls.new if _passed_in(rerun.get(spec.id), i, spec.id, base_failed.get(i, 0))}
        new = cls.new - flaky
        if flaky:
            findings.append(_finding(
                FindingKind.FLAKY, Severity.NON_BLOCKING, False, flaky,
                f"{spec.id}: failed once, passed on re-run", spec.id))

        # rule 3: new failure vs baseline
        for item in new:
            fail(item, spec, messages.get(item))
        still = cls.still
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
        if spec.id in ev.noop_checks:
            quality[spec.id] = EvidenceQuality.NONE

        # rule 4: old tests against new code
        sub = ev.subset.get(spec.id) if spec.has_run_subset else None
        if sub is not None:
            sub_messages = {t.id: t.message for t in (sub.tests or ())}
            by_id = {t.id: t for t in (sub.tests or ())}
            unstable = {u.id for u in base.unstable} if base is not None else set()
            for item in _classify(spec, sub, base).new - unstable:
                test = by_id.get(item)
                if test is not None and _covered(spec, test):
                    continue
                fail(item, spec, sub_messages.get(item))

        # rule 5: disappeared or skipped vs the stable baseline, by occurrence count
        if run.tests is not None and base is not None and base.tests is not None:
            run_by_id = {t.id: t for t in run.tests}
            gone: dict[str, int] = {}
            skipped: list[str] = []
            for bt in base.tests:
                if _covered(spec, bt):
                    continue
                now = run_by_id.get(bt.id)
                if now is None:
                    gone[bt.id] = bt.count
                elif now.count < bt.count:
                    gone[bt.id] = bt.count - now.count
                elif bt.status is TestStatus.PASSED and now.status is TestStatus.SKIPPED:
                    skipped.append(bt.id)
            if gone:
                lost = sum(gone.values())
                text = (f"{spec.id}: {lost} test instance(s) of {len(gone)} test id(s) disappeared compared "
                        f"with baseline: {_sample(gone)}")
                findings.append(_finding(FindingKind.DISAPPEARED_TEST, Severity.BLOCKING, True, gone, text,
                                         spec.id))
                fail(f"disappeared:{spec.id}", spec, f"{text}; restore them or declare may_change")
            if skipped:
                text = (f"{spec.id}: {len(skipped)} test(s) became skipped compared with baseline: "
                        f"{_sample(skipped)}")
                findings.append(_finding(FindingKind.SKIPPED_TEST, Severity.BLOCKING, True, skipped, text,
                                         spec.id))
                fail(f"skipped:{spec.id}", spec, f"{text}; run them again or declare may_change")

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
