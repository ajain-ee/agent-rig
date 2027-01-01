"""Shared shapes for the verdict engine (design D4).

All types are immutable and JSON round-trippable via ``to_jsonable`` /
``from_jsonable``. Nothing here performs I/O.
"""

from __future__ import annotations

import dataclasses
import types as _pytypes
import typing
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, TypeVar


class RunState(str, Enum):
    """How a check run ended, as observed by the host adapter."""

    EXITED = "exited"
    TIMED_OUT = "timed-out"
    SANDBOX_DIED = "sandbox-died"


class TestStatus(str, Enum):
    __test__ = False  # not a pytest test class

    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"


FAILING_STATUSES = frozenset({TestStatus.FAILED, TestStatus.ERROR})


class EvidenceQuality(str, Enum):
    PER_TEST = "per-test"
    EXIT_ONLY = "exit-only"
    NONE = "none"


class GateStatus(str, Enum):
    GREEN = "green"
    RED = "red"
    ESCALATE_INFRA = "escalate-infra"
    ESCALATE_NO_CHECKS = "escalate-no-checks"
    ESCALATE_UNSTABLE = "escalate-unstable"


class Severity(str, Enum):
    BLOCKING = "blocking"
    NON_BLOCKING = "non-blocking"


class FindingKind(str, Enum):
    FLAKY = "flaky"
    DISAPPEARED_TEST = "disappeared-test"
    SKIPPED_TEST = "skipped-test"
    SECRET = "secret"
    PER_TEST_UNAVAILABLE = "per-test-comparison-unavailable"
    NOT_EVALUABLE = "not-evaluable"
    ZERO_TESTS = "zero-tests"
    BASELINE_STILL_FAILING = "baseline-still-failing"
    CHECK_BROKEN = "check-broken"
    UNSTABLE_TESTS = "unstable-tests"
    NO_OP_CHECK = "no-op-check"


@dataclass(frozen=True)
class TestResult:
    __test__ = False  # not a pytest test class

    id: str
    status: TestStatus
    file: str | None = None
    message: str | None = None
    count: int = 1                     # instances of this id in the report
    failed_count: int = -1             # failed instances; a negative value means "from the status"

    def __post_init__(self) -> None:
        if self.failed_count < 0:
            object.__setattr__(self, "failed_count",
                               self.count if self.status in FAILING_STATUSES else 0)


@dataclass(frozen=True)
class CoverageFile:
    path: str
    covered_lines: tuple[int, ...]
    uncovered_lines: tuple[int, ...]
    line_rate: float


@dataclass(frozen=True)
class Coverage:
    files: tuple[CoverageFile, ...]


@dataclass(frozen=True)
class Unparseable:
    """Returned by parsers instead of raising (spec: report-parsing)."""

    file: str
    reason: str


DEFAULT_MIN_RUNS = 2
DEFAULT_MAX_RUNS = 3
DEFAULT_UNSTABLE_THRESHOLD = 0.20
HARD_MAX_RUNS = 5


@dataclass(frozen=True)
class Stability:
    """Baseline probe settings for one check (spec: baseline-stability)."""

    min_runs: int = DEFAULT_MIN_RUNS
    max_runs: int = DEFAULT_MAX_RUNS
    unstable_threshold: float = DEFAULT_UNSTABLE_THRESHOLD


@dataclass(frozen=True)
class UnstableTest:
    """A baseline test that did not agree across probe runs."""

    id: str
    seen: tuple[str, ...] = ()         # statuses seen, or "absent" for a run without it
    flips: int = 1


@dataclass(frozen=True)
class CheckSpec:
    """A check declaration. S1's policy loader produces this.

    ``junit`` is a plain file name in ``$HARNESS_OUT``, or a tuple of glob patterns
    relative to the project root.
    """

    id: str
    junit: str | tuple[str, ...] | None = None
    coverage: str | None = None
    has_run_subset: bool = False
    may_change: tuple[str, ...] = ()
    tier: int = 0
    hidden: bool = False
    stability: Stability = Stability()


@dataclass(frozen=True)
class CheckOutcome:
    """Result of one check run. Baseline entries use the same shape.

    ``tests`` is None when the check has no per-test report.
    ``report_error`` is set when a declared report was missing or unparseable.
    """

    check_id: str
    exit_code: int | None
    run_state: RunState = RunState.EXITED
    duration: float | None = None
    tests: tuple[TestResult, ...] | None = None
    coverage: Coverage | None = None
    report_error: str | None = None
    report_missing: bool = False              # a declared JUnit report was absent (not unparseable)
    unstable: tuple[UnstableTest, ...] = ()   # baseline only: ids that did not agree across probe runs
    runs: int = 1                             # baseline only: how many probe runs were made


@dataclass(frozen=True)
class Finding:
    kind: FindingKind
    severity: Severity
    retryable: bool
    subjects: tuple[str, ...]
    message: str
    check_id: str | None = None


@dataclass(frozen=True)
class FeedbackItem:
    """What the loop may tell the writer. Hidden failures carry a name only."""

    subject: str
    hidden: bool
    excerpt: str | None = None


@dataclass(frozen=True)
class Evidence:
    """Everything the engine judges (host-observed; no I/O)."""

    specs: tuple[CheckSpec, ...]
    baseline: dict[str, CheckOutcome]
    run: dict[str, CheckOutcome]
    subset: dict[str, CheckOutcome] = field(default_factory=dict)
    secrets: tuple[str, ...] = ()
    noop_checks: tuple[str, ...] = ()         # ids of checks whose command only does nothing


@dataclass(frozen=True)
class GateResult:
    status: GateStatus
    findings: tuple[Finding, ...] = ()
    failing_set: tuple[str, ...] = ()
    evidence_quality: dict[str, EvidenceQuality] = field(default_factory=dict)
    feedback: tuple[FeedbackItem, ...] = ()
    reason: str | None = None


# --- JSON round trip -------------------------------------------------------

T = TypeVar("T")


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, (tuple, list)):
        return [to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_jsonable(v) for k, v in obj.items()}
    return obj


def from_jsonable(cls: Any, data: Any) -> Any:
    if data is None:
        return None
    origin = typing.get_origin(cls)
    if origin in (typing.Union, _pytypes.UnionType):
        args = [a for a in typing.get_args(cls) if a is not type(None)]
        return from_jsonable(args[0], data)
    if origin is tuple:
        inner = typing.get_args(cls)[0]
        return tuple(from_jsonable(inner, x) for x in data)
    if origin is dict:
        inner = typing.get_args(cls)[1]
        return {k: from_jsonable(inner, v) for k, v in data.items()}
    if isinstance(cls, type) and issubclass(cls, Enum):
        return cls(data)
    if dataclasses.is_dataclass(cls):
        hints = typing.get_type_hints(cls)
        return cls(**{f.name: from_jsonable(hints[f.name], data[f.name])
                      for f in dataclasses.fields(cls) if f.name in data})
    return data
