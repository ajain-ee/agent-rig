## ADDED Requirements

### Requirement: The gate replays the base commit's recipe
Each gate VM SHALL run the recipe read from the base commit against the candidate tree, with the prelude, the window rules, the declared-input trigger and the fingerprint probes of the recipe specifications, and SHALL record the recipe digest and the VM's image identity in the gate record.

#### Scenario: Candidate tree, base recipe
- **WHEN** a candidate changes a lockfile and leaves the script unchanged
- **THEN** the gate VM runs the base script against the candidate tree and reports the input change

#### Scenario: Digest recorded
- **WHEN** a gate finishes
- **THEN** the gate record holds the recipe digest and the image identity

#### Scenario: Same environment as the baseline
- **WHEN** a gate VM is created
- **THEN** its recipe digest equals the baseline's unless the policy or script changed at base
