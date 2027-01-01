## MODIFIED Requirements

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
