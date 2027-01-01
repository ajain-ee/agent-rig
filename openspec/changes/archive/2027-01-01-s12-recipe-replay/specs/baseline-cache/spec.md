## MODIFIED Requirements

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
