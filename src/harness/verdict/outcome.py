"""Build a CheckOutcome from host-observed facts and raw report bytes (pure)."""

from __future__ import annotations

from typing import Sequence

from harness.parsers.coverage import parse_cobertura
from harness.parsers.junit import parse_junit, parse_junit_files
from harness.verdict.types import CheckOutcome, CheckSpec, RunState, Unparseable


def build_outcome(
    spec: CheckSpec,
    *,
    exit_code: int | None,
    run_state: RunState = RunState.EXITED,
    duration: float | None = None,
    junit: bytes | None = None,
    junit_files: Sequence[tuple[str, bytes]] | None = None,
    junit_error: str | None = None,
    coverage: bytes | None = None,
) -> CheckOutcome:
    """Parse declared reports. A declared report that is absent or unparseable
    sets ``report_error`` (rule 1); it never raises."""
    errors: list[str] = []
    tests = None
    cov = None
    missing = False

    if junit_error is not None and spec.junit is not None:
        errors.append(f"{spec.id}: {junit_error}")
    elif isinstance(spec.junit, tuple):
        if not junit_files:
            missing = True
            errors.append(f"{spec.id}: declared JUnit report {', '.join(spec.junit)} is missing")
        else:
            parsed = parse_junit_files(junit_files)
            if isinstance(parsed, Unparseable):
                errors.append(f"{spec.id}: {parsed.file} unparseable ({parsed.reason})")
            else:
                tests = parsed
    elif spec.junit is not None:
        if junit is None:
            missing = True
            errors.append(f"{spec.id}: declared JUnit report {spec.junit} is missing")
        else:
            parsed = parse_junit(junit, spec.junit)
            if isinstance(parsed, Unparseable):
                errors.append(f"{spec.id}: {parsed.file} unparseable ({parsed.reason})")
            else:
                tests = parsed

    if spec.coverage is not None:
        if coverage is None:
            errors.append(f"{spec.id}: declared coverage report {spec.coverage} is missing")
        else:
            parsed_cov = parse_cobertura(coverage, spec.coverage)
            if isinstance(parsed_cov, Unparseable):
                errors.append(f"{spec.id}: {parsed_cov.file} unparseable ({parsed_cov.reason})")
            else:
                cov = parsed_cov

    return CheckOutcome(
        check_id=spec.id,
        exit_code=exit_code,
        run_state=run_state,
        duration=duration,
        tests=tests,
        coverage=cov,
        report_error="; ".join(errors) if errors else None,
        report_missing=missing,
    )
