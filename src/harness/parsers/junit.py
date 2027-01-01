"""JUnit XML parser. Input is untrusted bytes from a VM that ran agent code.

The statuses are runner-neutral: passed, failed, error, skipped. A test id that occurs more than
once keeps its occurrence count; the worst status is the one shown for the id.
"""

from __future__ import annotations

from typing import Sequence

from defusedxml import ElementTree as SafeET

from harness.verdict.types import TestResult, TestStatus, Unparseable

MAX_REPORT_BYTES = 50 * 1024 * 1024
MESSAGE_LIMIT = 300

# Higher rank wins when one test ID appears more than once (a failure wins).
_RANK = {
    TestStatus.ERROR: 3,
    TestStatus.FAILED: 2,
    TestStatus.SKIPPED: 1,
    TestStatus.PASSED: 0,
}


def _excerpt(el) -> str | None:
    text = el.get("message") or (el.text or "").strip()
    if not text:
        return None
    return text[:MESSAGE_LIMIT]


def _status(case) -> tuple[TestStatus, str | None]:
    found: list[tuple[TestStatus, str | None]] = []
    for child in case:
        tag = child.tag
        if tag == "error":
            found.append((TestStatus.ERROR, _excerpt(child)))
        elif tag == "failure":
            found.append((TestStatus.FAILED, _excerpt(child)))
        elif tag == "skipped":
            found.append((TestStatus.SKIPPED, _excerpt(child)))
    if not found:
        return TestStatus.PASSED, None
    return max(found, key=lambda s: _RANK[s[0]])


def _instances(data: bytes, name: str, max_bytes: int) -> list[TestResult] | Unparseable:
    if len(data) > max_bytes:
        return Unparseable(name, f"report exceeds size cap of {max_bytes} bytes")
    try:
        root = SafeET.fromstring(data)
    except Exception as exc:  # defusedxml raises several distinct types
        return Unparseable(name, f"{type(exc).__name__}: {exc}")
    if root.tag not in ("testsuites", "testsuite"):
        return Unparseable(name, f"unexpected root element <{root.tag}>")
    out: list[TestResult] = []
    for case in root.iter("testcase"):
        case_name = case.get("name")
        if case_name is None:
            return Unparseable(name, "testcase without a name")
        classname = case.get("classname") or ""
        test_id = f"{classname}::{case_name}" if classname else case_name
        status, message = _status(case)
        out.append(TestResult(test_id, status, file=case.get("file"), message=message))
    return out


def _combine(instances: Sequence[TestResult]) -> tuple[TestResult, ...]:
    by_id: dict[str, TestResult] = {}
    for inst in instances:
        prev = by_id.get(inst.id)
        if prev is None:
            by_id[inst.id] = TestResult(inst.id, inst.status, inst.file, inst.message, 1,
                                        1 if inst.status in (TestStatus.FAILED, TestStatus.ERROR) else 0)
            continue
        failed = prev.failed_count + (1 if inst.status in (TestStatus.FAILED, TestStatus.ERROR) else 0)
        worst = inst if _RANK[inst.status] > _RANK[prev.status] else prev
        by_id[inst.id] = TestResult(inst.id, worst.status, worst.file, worst.message, prev.count + 1, failed)
    return tuple(by_id[k] for k in sorted(by_id))


def parse_junit(
    data: bytes, name: str = "junit.xml", max_bytes: int = MAX_REPORT_BYTES
) -> tuple[TestResult, ...] | Unparseable:
    """Parse JUnit bytes into per-test results, or return Unparseable. Never raises."""
    got = _instances(data, name, max_bytes)
    if isinstance(got, Unparseable):
        return got
    return _combine(got)


def parse_junit_files(
    files: Sequence[tuple[str, bytes]], max_bytes: int = MAX_REPORT_BYTES
) -> tuple[TestResult, ...] | Unparseable:
    """Parse several report files and merge them. The same id in two files counts twice.

    Any unparseable file makes the whole report unparseable, and so does a merged size over the cap."""
    total = sum(len(d) for _, d in files)
    if total > max_bytes:
        return Unparseable("merged reports", f"reports total {total} bytes, over the cap of {max_bytes}")
    merged: list[TestResult] = []
    for name, data in files:
        got = _instances(data, name, max_bytes)
        if isinstance(got, Unparseable):
            return got
        merged.extend(got)
    return _combine(merged)
