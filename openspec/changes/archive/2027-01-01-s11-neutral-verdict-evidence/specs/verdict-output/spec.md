## MODIFIED Requirements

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
