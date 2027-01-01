# verdict-output Specification

## Purpose
TBD - created by archiving change s2-verdict-engine. Update Purpose after archive.
## Requirements
### Requirement: Structured gate result
The system SHALL return a structured `GateResult` with a status of green, red, escalate-infra, escalate-no-checks or escalate-unstable, a list of findings, a failing set, evidence quality per check and a feedback view.

#### Scenario: Green with findings
- **WHEN** no test is new-failing and only a flaky or unstable-test finding exists
- **THEN** status is green and the finding is listed as non-blocking

#### Scenario: Machine-readable output
- **WHEN** a result is serialised
- **THEN** it round-trips to the same structure without parsing prose

#### Scenario: Unstable check
- **WHEN** a baseline check exceeded its unstable threshold
- **THEN** status is escalate-unstable and the reason names the check and its flipping tests

### Requirement: Findings have severity and retryable flag
The system SHALL give each finding a kind, a severity of blocking or non-blocking, a `retryable` flag, subject IDs and a message. The kinds SHALL include `check-broken` (blocking, retryable), `unstable-tests` and `no-op-check` (non-blocking).

#### Scenario: Disappeared test is retryable
- **WHEN** a disappeared-test finding is produced
- **THEN** its severity is blocking and `retryable` is true

#### Scenario: Broken check is retryable
- **WHEN** a `check-broken` finding is produced
- **THEN** its severity is blocking and `retryable` is true

#### Scenario: Flaky and unstable are not blocking
- **WHEN** a flaky or unstable-tests finding is produced
- **THEN** its severity is non-blocking

### Requirement: Canonical failing set
The system SHALL produce a sorted, deduplicated failing set of keys: test IDs, `check:<id>` for a check failing as a whole, and `disappeared:<id>`, `skipped:<id>` or `secret:<description>` for retryable blocking findings. It MUST exclude flaky tests.

#### Scenario: Same failure twice
- **WHEN** two gates fail with the same test IDs in a different order
- **THEN** their failing sets are equal

#### Scenario: Retryable finding is part of the set
- **WHEN** a test disappeared
- **THEN** `disappeared:<id>` is in the failing set so repeated deletion is detected as the same failure

#### Scenario: Flaky excluded
- **WHEN** a test is classified flaky
- **THEN** it is not in the failing set

### Requirement: Evidence quality
The system SHALL record, per check, whether the signal was per-test, exit-code-only or none.

#### Scenario: Check without report
- **WHEN** a check declared no report
- **THEN** its evidence quality is exit-code-only

#### Scenario: Check with report
- **WHEN** a check produced a parseable JUnit report
- **THEN** its evidence quality is per-test

### Requirement: Hidden-check redaction
The system SHALL build the feedback view so that a failing hidden check contains only the scenario name, never an excerpt, assertion text or code.

#### Scenario: Hidden failure
- **WHEN** a hidden check fails with an assertion message
- **THEN** the feedback view contains the scenario name only

#### Scenario: Declared failure
- **WHEN** a declared check fails
- **THEN** the feedback view may include a short excerpt

### Requirement: Purity and determinism
The system SHALL perform no I/O, network access or model calls in the engine, and MUST return the same result for the same inputs.

#### Scenario: Repeated evaluation
- **WHEN** the same evidence is judged twice
- **THEN** both results are equal

### Requirement: Shared shapes for baseline and runs
The system SHALL use the same `CheckOutcome` shape for baseline entries and run results.

#### Scenario: Baseline comparison
- **WHEN** a baseline outcome and a run outcome for the same check are compared
- **THEN** no conversion step is needed

