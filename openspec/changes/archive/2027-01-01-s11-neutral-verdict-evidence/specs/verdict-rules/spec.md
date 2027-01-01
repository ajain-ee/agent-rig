## MODIFIED Requirements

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
