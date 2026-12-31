## ADDED Requirements

### Requirement: A gated run becomes PASS or PASS-WITH-FINDINGS
The system SHALL turn outcome `gated` into `PASS` when every check has per-test evidence and every finding of the last green gate is minor (`lockfile-changed`, `build-config-changed`, `protected-path-changed`, `secret-scan-unavailable`, `baseline-still-failing`). Otherwise, including any finding of another or unknown kind, it SHALL give `PASS-WITH-FINDINGS`. Every finding, minor or not, SHALL be listed in the report. Protected paths that were restored SHALL be reported but SHALL NOT by themselves prevent `PASS`.

#### Scenario: Clean gate
- **WHEN** the last green gate has no findings and every check has per-test evidence
- **THEN** the verdict is `PASS`

#### Scenario: Minor findings only
- **WHEN** the gate's only findings are `lockfile-changed` and `secret-scan-unavailable`
- **THEN** the verdict is `PASS` and both findings are listed in the report

#### Scenario: Engine finding
- **WHEN** the gate reports a flaky test
- **THEN** the verdict is `PASS-WITH-FINDINGS` and the finding is listed

#### Scenario: Substantive intake finding
- **WHEN** the intake reports `secret-scan-failed`
- **THEN** the verdict is `PASS-WITH-FINDINGS`

#### Scenario: Unknown finding kind
- **WHEN** a finding has a kind that is not on the minor list
- **THEN** the verdict is `PASS-WITH-FINDINGS`

#### Scenario: Exit-code-only evidence
- **WHEN** any check has evidence quality `exit-only` or `none`
- **THEN** the verdict is `PASS-WITH-FINDINGS`

#### Scenario: Only a restored path
- **WHEN** the only difference from a clean run is a protected path that was restored from base
- **THEN** the verdict is `PASS` and the restored path is listed

### Requirement: Escalations keep their reason
The system SHALL leave an escalated run as `ESCALATE(<reason>)` with the reason the loop or the budget gave, and SHALL NOT build a branch for it.

#### Scenario: Loop escalation
- **WHEN** the loop ends `escalate` with reason `loop`
- **THEN** the verdict is `ESCALATE(loop)`, there is no branch and the last patch is named in the report

### Requirement: The verdict is computed on the host from stored records
The system SHALL compute the verdict from the run folder's records (`gate-<n>.json`, `intake-<n>.json`, the loop outcome), not from any text the agent produced. A missing or unreadable record for the last green gate SHALL give `ESCALATE(infra)`.

#### Scenario: Agent claims success
- **WHEN** the agent's message says "all checks pass" and the last gate was red
- **THEN** the verdict is not `PASS`

#### Scenario: Missing record
- **WHEN** `gate-<n>.json` for the last verified iteration cannot be read
- **THEN** the run ends `ESCALATE(infra)` and the report says which record is missing

### Requirement: A pass needs a branch
The system SHALL NOT end a run `PASS` or `PASS-WITH-FINDINGS` unless the branch was built.

#### Scenario: Branch build fails
- **WHEN** the gate is green and the branch cannot be built
- **THEN** the verdict is `ESCALATE(infra)`, the patch is kept and the report says the gate was green

### Requirement: Exit code
The system SHALL exit 0 for `PASS` and `PASS-WITH-FINDINGS`, 1 for any `ESCALATE`, and 2 for a usage error.

#### Scenario: Escalation exit
- **WHEN** a run ends `ESCALATE(budget)`
- **THEN** the exit code is 1
