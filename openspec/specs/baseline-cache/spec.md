# baseline-cache Specification

## Purpose
TBD - created by archiving change s5-baseline-and-gate. Update Purpose after archive.
## Requirements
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
The system SHALL cache a baseline under a key made of the base SHA, the policy hash, the recipe digest, the prelude version, the hidden-checks hash (a fixed value while hidden checks do not exist), the tool versions (the `sbx` version), the stability settings of every check, the project root and a baseline format version. A change to any part SHALL cause a new baseline run. The entry SHALL also store the environment fingerprint of `environment-fingerprint`, which is data and not part of the key.

#### Scenario: Same key, no re-run
- **WHEN** a second run starts with the same base SHA, policy hash, recipe digest, prelude version, tool versions and stability settings
- **THEN** the cached baseline is used and no baseline VM is created

#### Scenario: Policy change
- **WHEN** the policy bytes at base differ
- **THEN** the baseline runs again

#### Scenario: Script change
- **WHEN** only the setup script's bytes differ between two base commits
- **THEN** the recipe digest differs and the baseline runs again

#### Scenario: Prelude change
- **WHEN** the prelude version changes
- **THEN** the baseline runs again

#### Scenario: Stability settings change
- **WHEN** a check's `max_runs` differs from the recorded one
- **THEN** the baseline runs again

#### Scenario: Entry from an older format
- **WHEN** a cache entry has an older format version
- **THEN** it is ignored and rebuilt

#### Scenario: Fingerprint stored
- **WHEN** a baseline is cached
- **THEN** its entry holds the image identity and the probe outputs

### Requirement: What is never cached
The system SHALL NOT cache a baseline that S2 judges infra (a missing or unparseable report), whose install failed, or whose VM died. The run SHALL end `ESCALATE(infra)` instead.

#### Scenario: Unparseable baseline report
- **WHEN** a baseline check's declared JUnit file is missing
- **THEN** the run is `ESCALATE(infra)` and no cache entry is written

### Requirement: Cache storage is host-owned and safe
The system SHALL write the cache from verified host-side data only, using the host file-safety module, SHALL write each entry atomically so a partial file is never readable, and SHALL ignore (and re-run over) an entry that is corrupt or does not parse. Each run SHALL also hold a copy as `baseline.json` in its run folder.

#### Scenario: Corrupt entry
- **WHEN** a cache file contains truncated JSON
- **THEN** it is ignored, the baseline re-runs and the entry is replaced

#### Scenario: Run folder copy
- **WHEN** a run uses a cached baseline
- **THEN** its run folder has a `baseline.json` equal to the cache entry

#### Scenario: Symlinked cache path
- **WHEN** the cache directory or entry is a symlink
- **THEN** the write is refused

