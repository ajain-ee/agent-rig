# check-integrity Specification

## Purpose
TBD - created by archiving change s11-neutral-verdict-evidence. Update Purpose after archive.
## Requirements
### Requirement: Report locations cleared before each check
The system SHALL remove every file matching a check's declared report patterns inside the VM before each run of that check (baseline probe runs, gate run and flake re-run), so any report found afterwards was written by that run.

#### Scenario: Stale reports removed
- **WHEN** the VM holds 343 old report files matching the pattern and the check then fails to compile
- **THEN** no report is found after the run

#### Scenario: Fresh report kept
- **WHEN** the check runs and writes a report
- **THEN** that report is the evidence

#### Scenario: Pattern limited to the project root
- **WHEN** a report pattern resolves outside the project root or through a symlink
- **THEN** it is refused and the check is treated as misconfigured infra

### Requirement: Broken check is a neutral fact
The system SHALL classify a candidate check run as broken, and red with a blocking retryable finding and the key `check:<id>`, when the baseline check had at least one test and either the declared report is absent and the exit code is non-zero, or the report holds zero tests. It SHALL NOT use runner-specific markers to decide this.

#### Scenario: Compile error, no report
- **WHEN** a check had 1,366 tests at baseline and now exits 101 with no report
- **THEN** the gate is red with `check:<id>` and a `check-broken` finding

#### Scenario: Report with zero tests
- **WHEN** a check had 3,281 tests and the report now has none
- **THEN** the gate is red with `check:<id>`

#### Scenario: Exit zero with no report
- **WHEN** a check declares a report, exits 0 and wrote none
- **THEN** the result is `ESCALATE(infra)` naming the check

#### Scenario: Baseline has no report
- **WHEN** the baseline check has no report
- **THEN** the result is `ESCALATE(infra)`

### Requirement: Checks that prove nothing
The system SHALL record a non-blocking finding for a check whose report has zero tests, or whose command consists only of no-op words (`true`, `:`, `echo`, `exit 0`). It MUST decide this from test counts and the command, never from how long the check ran.

#### Scenario: Fast real suite
- **WHEN** a check runs 1,366 tests in 1.3 seconds
- **THEN** no proves-nothing finding is recorded

#### Scenario: No-op command
- **WHEN** a check's command is `true`
- **THEN** a `no-op-check` finding is recorded

#### Scenario: Nothing left
- **WHEN** every check is a no-op or has zero tests
- **THEN** the result is `ESCALATE(no-checks)`

### Requirement: Several report files are merged
The system SHALL accept several report files for one check, copy them out one file at a time under the existing size caps, parse each, and merge the testcases. The total number of files SHALL NOT exceed 1,000 and the merged size SHALL NOT exceed the parser cap.

#### Scenario: Per-class reports
- **WHEN** a pattern matches 343 files, one per test class
- **THEN** all testcases are returned as one result

#### Scenario: Too many files
- **WHEN** a pattern matches more than 1,000 files
- **THEN** the check is treated as misconfigured infra naming the limit

#### Scenario: One file unparseable
- **WHEN** one of several files is malformed
- **THEN** the whole check's report is unparseable

