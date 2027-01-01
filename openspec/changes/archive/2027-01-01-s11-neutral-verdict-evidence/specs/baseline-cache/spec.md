## MODIFIED Requirements

### Requirement: Baseline runs the checks on the base commit
The system SHALL run every policy check on the base commit in fresh VMs (clean base checkout, base lockfile install) using the adaptive probe of `baseline-stability`, and record each check's stable set, unstable ids, per-id counts and duration in S2's `CheckOutcome` shape.

#### Scenario: Pre-existing failures recorded
- **WHEN** two tests already fail on the base commit in every probe run
- **THEN** `baseline.json` lists them as stable failing and they are not counted against the candidate later

#### Scenario: Durations recorded
- **WHEN** the baseline finishes
- **THEN** each check's duration (the longest probe run) is stored so the gate can choose a timeout

#### Scenario: Unstable check
- **WHEN** a check's unstable share exceeds its threshold
- **THEN** the run ends `ESCALATE(unstable-check)` and no cache entry is written

### Requirement: Cache key
The system SHALL cache a baseline under a key made of the base SHA, the policy hash, the install command, the hidden-checks hash (a fixed value while hidden checks do not exist), the tool versions (the `sbx` version and the sandbox image or template identity when available), the stability settings of every check and a baseline format version. A change to any part SHALL cause a new baseline run.

#### Scenario: Same key, no re-run
- **WHEN** a second run starts with the same base SHA, policy hash, install command, tool versions and stability settings
- **THEN** the cached baseline is used and no baseline VM is created

#### Scenario: Policy change
- **WHEN** the policy bytes at base differ
- **THEN** the baseline runs again

#### Scenario: Stability settings change
- **WHEN** a check's `max_runs` differs from the recorded one
- **THEN** the baseline runs again

#### Scenario: Old single-run entry
- **WHEN** a cache entry has an older format version
- **THEN** it is ignored and rebuilt
