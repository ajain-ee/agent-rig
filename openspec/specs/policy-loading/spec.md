# policy-loading Specification

## Purpose
TBD - created by archiving change s1-policy-and-run-store. Update Purpose after archive.
## Requirements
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
The system SHALL validate and preserve `sandbox`, `network`, `protected`, `generated`, `paths`, `sensors`, `install` and `root` as typed data. It SHALL act on `checks`, `may_change`, `install`, `root`, `network.registries`, `protected` and `generated`, and SHALL NOT yet act on `sandbox`, `paths` or `sensors`.

#### Scenario: Other keys kept
- **WHEN** a valid file sets `protected: [extra/**]`
- **THEN** the loaded policy exposes `protected` as `["extra/**"]`

#### Scenario: Acted-on keys reach the gate
- **WHEN** a valid file sets `network: { registries: [pypi.org] }` and `generated: [src/api/**]`
- **THEN** the gate opens only `pypi.org` during install and excludes `src/api/**` from the diff size

### Requirement: Policy produces CheckSpec
The system SHALL produce for each declared check a `CheckSpec` (id, junit, coverage, has_run_subset, may_change, tier, hidden, stability) and keep the check's `run` and `run_subset` commands alongside it. `junit` SHALL be either a plain file name in the output directory or a list of glob patterns relative to the project root. `stability` SHALL hold `min_runs`, `max_runs` and `unstable_threshold` with their defaults. It MUST merge repo-wide `may_change`, the per-task `--may-change` globs and any per-check globs into each spec's `may_change`.

#### Scenario: Reports and subset
- **WHEN** a check declares `reports: {junit: unit.xml}` and a `run_subset`
- **THEN** its `CheckSpec` has `junit="unit.xml"`, `has_run_subset=True`, and the subset command is kept

#### Scenario: Several report files
- **WHEN** a check declares `reports: {junit: ["target/surefire-reports/TEST-*.xml"]}`
- **THEN** its `CheckSpec` carries that pattern list

#### Scenario: Stability keys
- **WHEN** a check declares `stability: {max_runs: 4, unstable_threshold: 0.3}`
- **THEN** its `CheckSpec` has `min_runs=2`, `max_runs=4` and `unstable_threshold=0.3`

#### Scenario: Unsafe pattern
- **WHEN** a report pattern starts with `/` or contains `..`, or matches a protected path
- **THEN** loading fails naming the check and the pattern

#### Scenario: Invalid stability values
- **WHEN** `max_runs` is above 5, `min_runs` is above `max_runs`, or `unstable_threshold` is outside 0 to 1
- **THEN** loading fails naming the key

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

### Requirement: Install key
The system SHALL accept an optional top-level `install` key holding one command string, validate its type, and expose it on the loaded policy. An empty or non-string value SHALL be a validation error naming `install`.

#### Scenario: Declared install
- **WHEN** a valid file sets `install: "uv sync --frozen"`
- **THEN** the loaded policy exposes that command

#### Scenario: Wrong type
- **WHEN** `install` is a list
- **THEN** loading fails with a type error naming `install`

#### Scenario: Several steps
- **WHEN** `install` is `"uv sync --frozen && docker pull postgres:16"`
- **THEN** it is kept as one command and run as a whole inside the network window

#### Scenario: Absent install
- **WHEN** the file has no `install` key
- **THEN** the loaded policy has no install command and no install is inferred for a declared policy

### Requirement: Project root
The system SHALL accept an optional top-level `root` key: a relative path inside the repo (default `.`), with no `..` and no absolute path. The install command and checks SHALL run from it, and the lockfile and manifests SHALL be read under it. The whole repository SHALL still be copied into the VM.

#### Scenario: Nested project
- **WHEN** a valid file sets `root: backend`
- **THEN** `install` and every check run in `backend/` and the lockfile is read from `backend/uv.lock`

#### Scenario: Files outside the root are present
- **WHEN** a check reads `deploy/db-roles.sql` from the repo root
- **THEN** the file is in the VM

#### Scenario: Escaping root rejected
- **WHEN** `root` is `../x` or `/etc`
- **THEN** loading fails with an error naming `root`

### Requirement: Recipe key
The system SHALL accept an optional top-level `recipe` mapping with the keys `setup` (a relative file path), `window_inputs` (a list of non-empty glob strings), `fingerprint` (a list of at most 8 non-empty command strings) and `notes` (a string of at most 2,000 characters). An unknown key, a wrong type, a path that is absolute or contains `..` or a backslash, or a limit exceeded SHALL be a validation error naming the key.

#### Scenario: Valid recipe
- **WHEN** a valid file declares `recipe: {setup: .harness/setup.sh, window_inputs: [go.mod, go.sum], fingerprint: ["go version"]}`
- **THEN** the loaded policy exposes those values

#### Scenario: Unknown recipe key
- **WHEN** the mapping has a key other than the four
- **THEN** loading fails naming `recipe.<key>`

#### Scenario: Wrong type
- **WHEN** `window_inputs` is a string
- **THEN** loading fails with a type error naming `recipe.window_inputs`

#### Scenario: Escaping setup path
- **WHEN** `setup` is `../x.sh` or `/etc/x`
- **THEN** loading fails naming `recipe.setup`

#### Scenario: Absent recipe
- **WHEN** the file has no `recipe` key
- **THEN** the policy behaves as before

### Requirement: Setup and install are exclusive
The system SHALL reject a policy that declares both `install` and `recipe.setup`, naming both keys.

#### Scenario: Both declared
- **WHEN** a file declares `install: "make deps"` and `recipe: {setup: s.sh}`
- **THEN** loading fails naming `install` and `recipe.setup`

#### Scenario: Only one declared
- **WHEN** a file declares only one of them
- **THEN** loading succeeds

### Requirement: The recipe script is a protected path
The system SHALL add the `recipe.setup` path to the loaded policy's protected paths, and a `may_change` pattern SHALL NOT remove it. `window_inputs` SHALL NOT be added to the protected paths.

#### Scenario: Candidate edits the script
- **WHEN** a candidate patch changes the file named by `recipe.setup`
- **THEN** it is handled as a protected-path change, exactly like a change to `.harness.yaml`

#### Scenario: may_change does not unprotect
- **WHEN** `may_change` contains a pattern that matches the script
- **THEN** the script is still protected

#### Scenario: Lockfile stays changeable
- **WHEN** a candidate changes a declared window input
- **THEN** it is not a protected-path change

