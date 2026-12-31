"""JUnit XML parser. Input is untrusted bytes from a VM that ran agent code."""

from __future__ import annotations

from defusedxml import ElementTree as SafeET

from harness.verdict.types import TestResult, TestStatus, Unparseable

MAX_REPORT_BYTES = 50 * 1024 * 1024
MESSAGE_LIMIT = 300

# Higher rank wins when one test ID appears more than once (a failure wins).
_RANK = {
    TestStatus.ERROR: 5,
    TestStatus.FAILED: 4,
    TestStatus.SKIPPED: 3,
    TestStatus.XFAIL: 2,
    TestStatus.XPASS: 1,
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
            marker = (child.get("type") or "").lower()
            status = TestStatus.XFAIL if "xfail" in marker else TestStatus.SKIPPED
            found.append((status, _excerpt(child)))
    if not found:
        return TestStatus.PASSED, None
    return max(found, key=lambda s: _RANK[s[0]])


def parse_junit(
    data: bytes, name: str = "junit.xml", max_bytes: int = MAX_REPORT_BYTES
) -> tuple[TestResult, ...] | Unparseable:
    """Parse JUnit bytes into per-test results, or return Unparseable. Never raises."""
    if len(data) > max_bytes:
        return Unparseable(name, f"report exceeds size cap of {max_bytes} bytes")
    try:
        root = SafeET.fromstring(data)
    except Exception as exc:  # defusedxml raises several distinct types
        return Unparseable(name, f"{type(exc).__name__}: {exc}")
    if root.tag not in ("testsuites", "testsuite"):
        return Unparseable(name, f"unexpected root element <{root.tag}>")

    by_id: dict[str, TestResult] = {}
    for case in root.iter("testcase"):
        case_name = case.get("name")
        if case_name is None:
            return Unparseable(name, "testcase without a name")
        classname = case.get("classname") or ""
        test_id = f"{classname}::{case_name}" if classname else case_name
        status, message = _status(case)
        result = TestResult(test_id, status, file=case.get("file"), message=message)
        prev = by_id.get(test_id)
        if prev is None or _RANK[result.status] > _RANK[prev.status]:
            by_id[test_id] = result
    return tuple(by_id[k] for k in sorted(by_id))
