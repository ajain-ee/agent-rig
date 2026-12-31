## ADDED Requirements

### Requirement: Policy is read from the base commit
The system SHALL read `.harness.yaml` with `git show <base>:.harness.yaml`, where `<base>` is the SHA recorded at run start. It MUST NOT open the working-tree file to obtain policy.

#### Scenario: Working-tree edit ignored
- **WHEN** the base commit has a policy with check `unit` and the working tree edits it to remove all checks
- **THEN** the loaded policy contains check `unit`

#### Scenario: Working-tree drift is reported
- **WHEN** the working-tree `.harness.yaml` differs from the base bytes
- **THEN** one notice line is printed, a `policy.notice` event is logged, and the base policy is used

#### Scenario: No policy at base
- **WHEN** the base commit has no `.harness.yaml`
- **THEN** the loader reports "no policy" and check inference applies

### Requirement: Strict schema validation
The system SHALL validate every level of `.harness.yaml` against the PRD §8 schema and MUST reject an unknown key at any level, naming the key and its path. It MUST check value types.

#### Scenario: Typo in a key
- **WHEN** the file contains `protectd: [x/**]`
- **THEN** loading fails with an error naming `protectd` and the policy is not used

#### Scenario: Unknown key inside a check
- **WHEN** a check contains `timeout_s: 30` and no such key is in the schema
- **THEN** loading fails with an error naming `checks[0].timeout_s`

#### Scenario: Wrong type
- **WHEN** `tier` is the string `"high"`
- **THEN** loading fails with a type error naming `checks[0].tier`

#### Scenario: Every key optional
- **WHEN** the file is an empty mapping
- **THEN** it is valid and declares no checks

### Requirement: Safe YAML loading
The system SHALL load YAML with safe semantics and MUST reject duplicate keys, anchors, aliases and non-plain tags.

#### Scenario: Duplicate key
- **WHEN** `checks` appears twice at the top level
- **THEN** loading fails with a duplicate-key error

#### Scenario: Duplicate key inside a check
- **WHEN** a check defines `run` twice
- **THEN** loading fails with a duplicate-key error

#### Scenario: Alias rejected
- **WHEN** the file uses a YAML anchor and alias
- **THEN** loading fails

### Requirement: Validate all keys, act on checks and may_change
The system SHALL validate and preserve `sandbox`, `network`, `protected`, `generated`, `paths` and `sensors` as typed data, and SHALL act only on `checks` and `may_change` in this change.

#### Scenario: Other keys kept
- **WHEN** a valid file sets `protected: [extra/**]`
- **THEN** the loaded policy exposes `protected` as `["extra/**"]`

### Requirement: Policy produces CheckSpec
The system SHALL produce for each declared check a `CheckSpec` (id, junit, coverage, has_run_subset, may_change, tier, hidden) and keep the check's `run` and `run_subset` commands alongside it. It MUST merge repo-wide `may_change`, the per-task `--may-change` globs and any per-check globs into each spec's `may_change`.

#### Scenario: Reports and subset
- **WHEN** a check declares `reports: {junit: unit.xml}` and a `run_subset`
- **THEN** its `CheckSpec` has `junit="unit.xml"`, `has_run_subset=True`, and the subset command is kept

#### Scenario: may_change merged
- **WHEN** the policy has `may_change: [a/**]`, the task passes `--may-change b/**`, and the check lists `c/**`
- **THEN** the check's `may_change` contains all three globs

#### Scenario: Duplicate check ids
- **WHEN** two checks share the id `unit`
- **THEN** loading fails with an error naming the id

### Requirement: Policy hash
The system SHALL compute the policy hash as the sha256 of the exact bytes returned by `git show`.

#### Scenario: Reformat changes the hash
- **WHEN** two policies are semantically equal but differ in whitespace
- **THEN** their hashes differ

#### Scenario: Same bytes, same hash
- **WHEN** the same base commit is loaded twice
- **THEN** the hashes are equal

### Requirement: Invalid policy escalates
The system SHALL end the run as `ESCALATE(bad-policy)` when a policy file exists at base but cannot be read or fails validation, and MUST still write `run.jsonl` and `report.md` with the errors.

#### Scenario: Broken YAML
- **WHEN** the base policy is not valid YAML
- **THEN** the run ends `ESCALATE(bad-policy)` and the report lists the parse error

#### Scenario: Empty checks list
- **WHEN** the base policy is valid and declares `checks: []`
- **THEN** the run ends `ESCALATE(no-checks)` and inference is not used
