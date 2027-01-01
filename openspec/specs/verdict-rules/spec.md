# verdict-rules Specification

## Purpose
TBD - created by archiving change s2-verdict-engine. Update Purpose after archive.
## Requirements
### Requirement: Rule pipeline order
The system SHALL evaluate evidence as a pipeline: validate, de-flake, restrict to the stable set, classify against baseline, collect findings. Rule 1 SHALL short-circuit; later rules SHALL accumulate findings and the worst outcome SHALL win.

#### Scenario: Infra beats a new failure
- **WHEN** one check has a missing baseline report and another has a new failing test
- **THEN** the result is `ESCALATE(infra)`

#### Scenario: Flaky pass runs before classification
- **WHEN** a test fails on the first run, passes on the re-run, and the baseline did not fail it
- **THEN** the gate is not red and a flaky finding is recorded

#### Scenario: Findings accumulate
- **WHEN** a deleted test fails against the new code and has also disappeared from the report
- **THEN** both the old-tests-against-new-code and the disappeared-test findings are recorded

#### Scenario: Unstable test excluded before classification
- **WHEN** a baseline-unstable test fails in the candidate run
- **THEN** it is not classified as a new failure

### Requirement: Missing or unparseable evidence is infra
The system SHALL return `ESCALATE(infra)` when a check has no exit code, when the baseline's declared report is missing or unparseable, when a candidate's declared report is unparseable, or when a candidate check exits 0 with its declared report missing, except where the run state is timed-out. A candidate check that exits non-zero with its declared report missing is a broken check, not infra.

#### Scenario: Baseline report missing
- **WHEN** a check declares a JUnit report and the baseline copied out no file
- **THEN** the result is `ESCALATE(infra)` naming the check

#### Scenario: Sandbox died
- **WHEN** the adapter reports the sandbox died during a check
- **THEN** the result is `ESCALATE(infra)`

#### Scenario: Candidate build broken
- **WHEN** a candidate check exits non-zero with no report and the baseline had tests
- **THEN** the gate is red with `check:<id>`, not infra

### Requirement: Flake re-run planning
The system SHALL provide `plan_reruns` that returns the failing checks to re-run once, and `judge` that accepts the first-run evidence and the re-run evidence.

#### Scenario: Plan lists only failing checks
- **WHEN** one of three checks has failing tests
- **THEN** `plan_reruns` returns only that check

#### Scenario: Whole check passes on re-run
- **WHEN** every test that failed in run 1 passes in the re-run
- **THEN** each is recorded as flaky and none counts toward the failing set

#### Scenario: Re-run report missing
- **WHEN** the re-run of a failing check has no parseable report
- **THEN** the result is `ESCALATE(infra)`

### Requirement: New failures against baseline
The system SHALL treat a stable test whose failed-instance count rose compared with baseline as red, and a test absent from the baseline that fails as red.

#### Scenario: Previously passing test fails
- **WHEN** a stable test passed at baseline and fails after the change
- **THEN** the gate is red and the test ID is in the failing set

#### Scenario: Baseline failure is excluded
- **WHEN** a stable test failed at baseline and still fails with the same failed count
- **THEN** it does not make the gate red

#### Scenario: Twin instance fails
- **WHEN** a test ID had 1 of 2 instances failing at baseline and 2 of 2 fail now
- **THEN** the gate is red for that ID

#### Scenario: New test fails
- **WHEN** a test absent from the baseline fails
- **THEN** the gate is red

### Requirement: Old tests against new code
The system SHALL treat a base version of a test that fails against the new code as red, only for checks that declare `run_subset`, unless covered by `may_change`.

#### Scenario: Old test fails on new code
- **WHEN** the subset run shows a base test failing and the check declares `run_subset`
- **THEN** the gate is red

#### Scenario: No `run_subset` declared
- **WHEN** a check does not declare `run_subset`
- **THEN** this rule is skipped for that check

#### Scenario: Covered by may_change
- **WHEN** the failing old test matches a `may_change` pattern
- **THEN** it is not red and is not repeated as a finding by rule 5

### Requirement: Disappeared and skipped tests
The system SHALL record one blocking, retryable finding per check for stable tests whose occurrence count fell (including to zero) or that became skipped, compared with baseline, unless covered by `may_change`. It SHALL NOT suppress these findings because of any runner-specific error marker.

#### Scenario: Test deleted
- **WHEN** a stable test present at baseline is absent after the change
- **THEN** a blocking retryable finding names it

#### Scenario: Lost instance
- **WHEN** a test ID had 3 instances at baseline and 2 now
- **THEN** a blocking retryable finding names the ID

#### Scenario: Test becomes skipped
- **WHEN** a passing stable test at baseline is now skipped
- **THEN** a blocking retryable finding names it

#### Scenario: Whole package vanishes
- **WHEN** a build break removes 200 tests and adds a failing synthetic test
- **THEN** one finding for the check lists the count and a sample of the lost ids, alongside the new failure

#### Scenario: Unstable test vanishes
- **WHEN** a baseline-unstable test is absent in the candidate run
- **THEN** no disappeared finding is recorded for it

### Requirement: Secrets
The system SHALL record a blocking retryable finding when host-supplied secret findings are present for the patch.

#### Scenario: Secret in patch
- **WHEN** the evidence includes a secret finding
- **THEN** a blocking retryable finding is recorded

### Requirement: Exit-code-only degradation
The system SHALL compare a check with no declared report by exit code only and MUST record a "per-test comparison unavailable" finding.

#### Scenario: Newly failing exit code
- **WHEN** a check without a report exited 0 at baseline and non-zero now
- **THEN** the gate is red with the check ID in the failing set

#### Scenario: Red at baseline, red now
- **WHEN** a check without a report exited non-zero at baseline and non-zero now
- **THEN** the comparison is recorded as not evaluable and does not make the gate red

### Requirement: Timeouts
The system SHALL treat a timed-out check as a failing check unless the baseline also timed out for that check.

#### Scenario: New hang
- **WHEN** a check times out and the baseline completed
- **THEN** the gate is red with the check ID in the failing set

#### Scenario: Baseline timed out too
- **WHEN** a check times out and the baseline also timed out
- **THEN** the result is `ESCALATE(infra)`

### Requirement: No vacuous pass
The system SHALL record a finding for a check that ran zero tests and SHALL return `ESCALATE(no-checks)` when no check yields any signal, judging by test counts and never by run duration.

#### Scenario: Zero tests
- **WHEN** a check with a report ran zero tests and the baseline also had zero
- **THEN** a non-blocking finding is recorded

#### Scenario: Nothing evaluable
- **WHEN** every check is zero-test, no-op or not evaluable
- **THEN** the result is `ESCALATE(no-checks)`

#### Scenario: Fast suite is real
- **WHEN** a suite of 1,366 tests finishes in 1.3 seconds
- **THEN** it counts as a real signal

### Requirement: Baseline-failing tests still failing
The system SHALL record a non-blocking finding listing test IDs that failed at baseline and still fail.

#### Scenario: Pre-existing failure remains
- **WHEN** a test failed at baseline and fails after the change
- **THEN** a non-blocking finding lists its ID

### Requirement: Non-zero exit with all tests passing
The system SHALL treat a per-test check that exits non-zero while no test failed as a failing check, unless the baseline did the same.

#### Scenario: Coverage threshold fails
- **WHEN** every test passes but the check exits non-zero and the baseline exited zero
- **THEN** the gate is red with `check:<id>` in the failing set

#### Scenario: Same at baseline
- **WHEN** the baseline also exited non-zero with every test passing
- **THEN** the gate is not red because of this check

### Requirement: Retryable blocking findings make the gate red
The system SHALL return a red status when any blocking retryable finding exists, so the loop can resume the writer.

#### Scenario: Deleted test turns the gate red
- **WHEN** a test disappeared and no test failed
- **THEN** the status is red and the failing set contains `disappeared:<id>`

