## MODIFIED Requirements

### Requirement: Baseline, gate and writer replay the same recipe
The system SHALL build the environment specification in one place from the policy and the base commit, and the baseline, the gate and the writer VM SHALL all use that specification, so that they run the same setup step with the same prelude, window rules and probes. The same function SHALL check the policy's `network.registries` against the host catalog, before any VM exists, and SHALL raise a recipe error naming the hosts that are not approved.

#### Scenario: Same digest everywhere
- **WHEN** a run performs a baseline, a gate and a writer VM setup
- **THEN** all three record the same recipe digest

#### Scenario: Install-only policy
- **WHEN** the policy has only `install:`
- **THEN** every VM runs that command exactly as before, plus the prelude

#### Scenario: Unapproved host is a recipe error
- **WHEN** the specification is built for a policy with a host the catalog does not approve
- **THEN** a recipe error is raised that names the host, and no specification is returned

#### Scenario: Every path checks
- **WHEN** the baseline, the gate, the writer VM and discovery's proof each need a specification
- **THEN** each one goes through the same check, and none of them can open a window for an unapproved host
