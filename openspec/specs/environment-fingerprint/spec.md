# environment-fingerprint Specification

## Purpose
TBD - created by archiving change s12-recipe-replay. Update Purpose after archive.
## Requirements
### Requirement: The image identity is recorded
The system SHALL read each VM's sandbox image identity through the adapter and SHALL record it with the baseline. When the sandbox cannot report one, the system SHALL record it as unknown.

#### Scenario: Identity recorded
- **WHEN** a baseline finishes
- **THEN** its entry holds the image identity reported by the baseline VMs

#### Scenario: Identity unavailable
- **WHEN** the adapter cannot report an identity
- **THEN** the entry records it as unknown and the run does not fail

### Requirement: Fingerprint probes run after the window closes
The system SHALL run each `recipe.fingerprint` command (at most 8) after the network is confirmed closed, as the exec user, from the project workdir, with a 30 second timeout each. It SHALL record for each its command, exit status and output limited to 2 KiB. A probe that fails, times out or cannot start SHALL be recorded as such and SHALL NOT fail the run.

#### Scenario: Probe output recorded
- **WHEN** the policy declares `fingerprint: ["go version"]` and it prints a line
- **THEN** the entry holds the command, exit 0 and that line

#### Scenario: Probe fails
- **WHEN** a probe exits non-zero
- **THEN** its exit status is recorded and the run continues

#### Scenario: Probe runs offline
- **WHEN** a probe runs
- **THEN** the network window is already closed

#### Scenario: Output capped
- **WHEN** a probe prints 10 KiB
- **THEN** 2 KiB are recorded and the entry notes the cut

#### Scenario: Too many probes
- **WHEN** the policy declares 9 probes
- **THEN** loading fails naming `recipe.fingerprint`

### Requirement: A baseline is reused only in the environment that produced it
Before a gate or writer VM uses a cached baseline, the system SHALL compare that VM's image identity with the identity recorded for the baseline. When both are known and differ, the system SHALL discard the entry and rebuild the baseline once before judging; when a second VM still differs, the run SHALL end `ESCALATE(infra)` naming both identities. An unknown identity on either side SHALL NOT cause a rebuild.

#### Scenario: Same image
- **WHEN** the gate VM's image identity equals the recorded one
- **THEN** the cached baseline is used

#### Scenario: Image changed since the baseline
- **WHEN** the gate VM's identity differs from the recorded one
- **THEN** the entry is discarded, the baseline is rebuilt, and the gate is retried against it

#### Scenario: Still different after a rebuild
- **WHEN** a second mismatch occurs in the same run
- **THEN** the run ends `ESCALATE(infra)` naming both identities

#### Scenario: Unknown identity
- **WHEN** the recorded identity is unknown
- **THEN** the baseline is used and no rebuild happens

