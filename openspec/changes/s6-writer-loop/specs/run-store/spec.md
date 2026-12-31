## MODIFIED Requirements

### Requirement: Every run ends with a log and a report
The system SHALL write `run.ended` and a `report.md` stub for every run that started, including every escalation. The stub MUST contain the run ID, task, base SHA, outcome, reason, policy source and hash, check list, and any validation errors.

#### Scenario: no-checks escalation
- **WHEN** a run ends `ESCALATE(no-checks)`
- **THEN** `run.jsonl` ends with `run.ended` and `report.md` exists with the reason

#### Scenario: bad-policy escalation
- **WHEN** a run ends `ESCALATE(bad-policy)`
- **THEN** `report.md` lists the validation errors

#### Scenario: Run reaches a terminal state
- **WHEN** policy loads with at least one check and the loop finishes
- **THEN** `run.ended` records outcome `gated` (the last gate was green) or `escalate` with a reason, and the report names the iteration of the last verified patch for a `gated` run

## ADDED Requirements

### Requirement: Writer and loop events
The system SHALL accept the events `writer.started`, `writer.session`, `writer.patch`, `loop.decision` and `loop.ended` in the event log and SHALL keep rejecting unknown events.

#### Scenario: Known event
- **WHEN** the loop logs `loop.decision`
- **THEN** the line is written to `run.jsonl`

#### Scenario: Unknown event
- **WHEN** code logs an event not in the list
- **THEN** the call fails

### Requirement: Gated outcome and the no-change reason
The system SHALL treat `gated` as an outcome meaning the last gate was green and the verified patch is stored, with the final verdict (`PASS` or `PASS-WITH-FINDINGS`) left to the report stage (S7). The system SHALL treat `no-change` as an escalation reason alongside the PRD §7 reasons.

#### Scenario: Gated run
- **WHEN** the loop ends on a green gate
- **THEN** `run.ended` has outcome `gated` and no `ESCALATE` reason

#### Scenario: No-change recorded
- **WHEN** a run ends `ESCALATE(no-change)`
- **THEN** `run.ended` and `report.md` both name the reason `no-change`
