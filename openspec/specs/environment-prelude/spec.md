# environment-prelude Specification

## Purpose
TBD - created by archiving change s12-recipe-replay. Update Purpose after archive.
## Requirements
### Requirement: The prelude runs before any setup step
The system SHALL run the harness-owned prelude in every VM that has a setup step, after the tree is copied and owned by the exec user and before the network window opens. A VM with no setup step SHALL NOT pay for the prelude wait.

#### Scenario: Order
- **WHEN** a VM with a setup step is prepared
- **THEN** the prelude guards finish before the window opens and before the setup step starts

#### Scenario: No setup step
- **WHEN** the policy has neither `install` nor `recipe.setup`
- **THEN** no prelude guard runs and no window opens

### Requirement: Wait for the boot-time package index update
The prelude SHALL wait until no `apt-get`, `apt` or `dpkg` process exists in the VM, for at most 60 seconds, polling without depending on any package beyond the base image. If the time runs out, the prelude SHALL log a `prelude.apt-timeout` event and continue; it SHALL NOT fail the run.

#### Scenario: Update still running
- **WHEN** an `apt-get update` is running when the prelude starts
- **THEN** the setup step starts only after it has exited

#### Scenario: Nothing running
- **WHEN** no apt process exists
- **THEN** the guard returns at once

#### Scenario: Lock never released
- **WHEN** an apt process is still running after 60 seconds
- **THEN** a `prelude.apt-timeout` event is logged and the setup step starts

### Requirement: Prelude items are stack-free and declare why they exist
The prelude SHALL consist of named guards. Each guard SHALL be idempotent, SHALL do nothing when its condition does not hold, and SHALL declare why it belongs in the prelude: it is stack-free and it fails intermittently or invisibly at discovery. No guard SHALL name a programming language, package manager, build tool or test runner.

#### Scenario: Every guard has a reason
- **WHEN** the prelude's guards are listed
- **THEN** each has a non-empty reason that states the stack-free and intermittent-or-invisible criteria

#### Scenario: No stack names
- **WHEN** the prelude's commands and names are scanned for language, package manager and build tool names
- **THEN** none is found

### Requirement: The prelude is versioned and logged
The prelude SHALL carry an integer version that is part of the recipe digest, and the run log SHALL record one event per guard with its outcome and duration.

#### Scenario: Version in the digest
- **WHEN** the prelude version changes
- **THEN** the recipe digest changes and cached baselines are not reused

#### Scenario: Events
- **WHEN** a VM's prelude finishes
- **THEN** the log holds one event per guard with its outcome and duration

