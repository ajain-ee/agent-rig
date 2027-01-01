# report-parsing Specification

## Purpose
TBD - created by archiving change s2-verdict-engine. Update Purpose after archive.
## Requirements
### Requirement: JUnit XML parsing
The system SHALL parse JUnit XML into per-test outcomes with a stable test ID, a status of passed, failed, error or skipped, and an occurrence count (`count`) and failed-instance count (`failed_count`) per ID. It SHALL NOT use runner-specific statuses.

#### Scenario: Plain report
- **WHEN** a JUnit file contains passed, failed and skipped testcases
- **THEN** each testcase is returned with its ID and the matching status

#### Scenario: Expected-failure marker is skipped
- **WHEN** a testcase is a skipped entry marked as an expected failure
- **THEN** its status is skipped

#### Scenario: Nested or multiple suites
- **WHEN** the root element contains several nested test suites
- **THEN** all testcases from every suite are returned

#### Scenario: Duplicate ids counted
- **WHEN** the same ID appears three times, once failing
- **THEN** the result has `count` 3 and `failed_count` 1 and status failed

#### Scenario: Several files
- **WHEN** testcases come from 130 files
- **THEN** the results are merged and the same ID in two files counts twice

### Requirement: Cobertura coverage parsing
The system SHALL parse Cobertura coverage XML into per-file line coverage.

#### Scenario: Valid coverage report
- **WHEN** a Cobertura file lists files with covered and uncovered lines
- **THEN** each file's covered lines and total line rate are returned

### Requirement: Hardened parsing of untrusted files
The system SHALL treat every report file as untrusted input. It MUST reject entity expansion and external references, and MUST enforce a maximum file size.

#### Scenario: Entity expansion attack
- **WHEN** a report contains a recursive entity definition
- **THEN** parsing fails safely and the report is treated as unparseable

#### Scenario: Oversized file
- **WHEN** a report exceeds the size cap
- **THEN** it is not parsed and is treated as unparseable

### Requirement: Hostile or inconsistent content
The system SHALL resolve inconsistent report content in favour of the failure.

#### Scenario: Duplicate test IDs
- **WHEN** the same test ID appears twice, once passing and once failing
- **THEN** the test is reported as failed with `count` 2 and `failed_count` 1

#### Scenario: Count attribute disagrees
- **WHEN** a suite's declared test count differs from the number of testcases
- **THEN** the actual testcases are used

### Requirement: Parse errors are reported, not swallowed
The system SHALL return a distinct unparseable result for malformed XML or missing files, and MUST NOT raise to the caller.

#### Scenario: Truncated XML
- **WHEN** a report ends mid-element
- **THEN** the parser returns an unparseable result naming the file

