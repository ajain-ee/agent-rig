# run-store Specification

## Purpose
TBD - created by archiving change s1-policy-and-run-store. Update Purpose after archive.
## Requirements
### Requirement: Run start
The system SHALL, on `harness run "<task>"`, generate a run ID on the host, record the base SHA from `git rev-parse HEAD`, and create `~/.harness/runs/<id>/`. The store root MUST be overridable with `HARNESS_HOME`.

#### Scenario: Run folder created
- **WHEN** `harness run "add a health endpoint"` is run in a git repo with a commit
- **THEN** a folder `<root>/runs/<id>/` exists and `run.jsonl` has a `run.started` event with the id, base SHA and task

#### Scenario: Not a git repo
- **WHEN** the command is run outside a git repository, or in one with no commit
- **THEN** it exits non-zero with a message and no run folder is created

### Requirement: Host-generated run IDs
The system SHALL generate the run ID on the host as a UTC timestamp plus random hex, and MUST NOT accept an ID from the task, policy, repo or any agent-provided input.

#### Scenario: Sortable
- **WHEN** two runs start one second apart
- **THEN** their IDs sort in start order

#### Scenario: Unique folder
- **WHEN** a folder with the generated ID already exists
- **THEN** creation fails rather than reusing it

### Requirement: Event log
The system SHALL append one JSON object per line to `run.jsonl`, each with a UTC timestamp and an event name, and MUST flush after each line. Events SHALL include `run.started`, `policy.notice`, `policy.loaded`, `policy.invalid` and `run.ended`.

#### Scenario: Append only
- **WHEN** a second event is logged
- **THEN** the first line is unchanged and the new line follows it

#### Scenario: Policy summary logged
- **WHEN** policy loads
- **THEN** `policy.loaded` records the source (declared or inferred), the hash and each check's id and source

### Requirement: Every run ends with a log and a report
The system SHALL write `run.ended` and a `report.md` stub for every run that started, including every escalation. The stub MUST contain the run ID, task, base SHA, outcome, reason, policy source and hash, check list, and any validation errors.

#### Scenario: no-checks escalation
- **WHEN** a run ends `ESCALATE(no-checks)`
- **THEN** `run.jsonl` ends with `run.ended` and `report.md` exists with the reason

#### Scenario: bad-policy escalation
- **WHEN** a run ends `ESCALATE(bad-policy)`
- **THEN** `report.md` lists the validation errors

#### Scenario: Policy loaded
- **WHEN** policy loads with at least one check
- **THEN** `run.ended` records outcome `started` with no verdict, and the report says later stages are not yet run

### Requirement: Host file operations refuse symlinks
The system SHALL perform all run-store file operations through one module that refuses a symlink as the target, refuses a symlink anywhere in the path below the store root, and refuses any path that resolves outside the root.

#### Scenario: Symlinked report
- **WHEN** `report.md` in the run folder is a symlink
- **THEN** the write is refused with an error

#### Scenario: Symlinked run folder
- **WHEN** the run folder path is a symlink to another directory
- **THEN** the run fails before writing anything

#### Scenario: Path escape
- **WHEN** a requested path contains `..` and resolves outside the store root
- **THEN** it is refused

### Requirement: New escalation reason
The system SHALL treat `bad-policy` and `host-not-approved` as escalation reasons alongside the PRD §7 reasons. `bad-policy` means the policy file cannot be read or fails validation; `host-not-approved` means a host the policy needs is not approved by the host catalog, which the repository author cannot fix.

#### Scenario: Reason recorded
- **WHEN** a run ends `ESCALATE(bad-policy)`
- **THEN** `run.ended` and `report.md` both name the reason `bad-policy`

#### Scenario: Host reason recorded
- **WHEN** a run ends `ESCALATE(host-not-approved)`
- **THEN** `run.ended` and `report.md` both name the reason `host-not-approved`, and the report is not labelled `bad-policy`

