# dependency-install Specification

## Purpose
TBD - created by archiving change s5-baseline-and-gate. Update Purpose after archive.
## Requirements
### Requirement: Install is an explicit phase before checks
The system SHALL run the policy's `install` command in the VM as its own step before any check runs. Checks SHALL NOT be relied on to install dependencies. When no `install` command is declared or inferred, the phase SHALL be skipped and the checks SHALL run with the network closed.

#### Scenario: Install runs first
- **WHEN** a gate runs a policy that has an `install` command and two checks
- **THEN** the install command finishes before either check starts

#### Scenario: No install command
- **WHEN** the policy has no `install` command and none is inferred
- **THEN** no network rule is opened and the checks run directly

### Requirement: Network window for install only
The system SHALL allow only the policy's `network.registries` for the duration of the install command. When it ends (whether it succeeded or not) the system SHALL remove those rules, SHALL restart the VM so that no process or connection from the window survives, and SHALL verify from inside the VM that a registry host is no longer reachable. If the check cannot confirm the network is closed, the run SHALL end `ESCALATE(infra)` before any check runs.

#### Scenario: Rules removed after install
- **WHEN** the install command finishes
- **THEN** the per-sandbox registry rules no longer exist and a connection attempt to a registry host from the VM fails

#### Scenario: Install fails
- **WHEN** the install command exits non-zero
- **THEN** the registry rules are still removed and the VM is still restarted

#### Scenario: Connection opened during install
- **WHEN** a process started by the install command holds an open connection to a registry host
- **THEN** after the window is closed that process and connection no longer exist

#### Scenario: Window cannot be confirmed closed
- **WHEN** after rule removal a registry host is still reachable from the VM
- **THEN** the run ends `ESCALATE(infra)` naming the host and no check runs

#### Scenario: Checks run with the registries closed
- **WHEN** a check tries to reach a registry host
- **THEN** the attempt is blocked and appears in the policy log

### Requirement: Nothing confidential while the window is open
The system SHALL NOT copy any file marked hidden, or any other file the writer must not see, into a VM until its network window is closed.

#### Scenario: Hidden file ordering
- **WHEN** a gate or baseline VM needs a hidden check
- **THEN** that file is copied in after the window is closed and never before

### Requirement: Install source
The baseline SHALL install from the base commit's lockfile. The gate SHALL install from the candidate tree's lockfile, after protected paths are restored. Neither SHALL install from a lockfile or cache produced by the writer VM.

#### Scenario: Gate installs the candidate lockfile
- **WHEN** the candidate adds a dependency to the lockfile
- **THEN** the gate installs from the candidate lockfile and the dependency is available to the checks

#### Scenario: No state from the writer
- **WHEN** a gate VM is created
- **THEN** it contains the clean base checkout plus the validated patch and nothing from the writer VM's disk

### Requirement: Lockfile change is reported, not blocked
When the candidate's lockfile differs from the base lockfile, the system SHALL report a non-blocking `lockfile-changed` finding and SHALL NOT escalate for that reason alone.

#### Scenario: Agent adds a dependency
- **WHEN** the patch changes `uv.lock`
- **THEN** the result carries a `lockfile-changed` finding and the status is decided by the checks

### Requirement: Install failure mapping
An install that fails during the baseline SHALL end the run `ESCALATE(infra)`, record the install command and the tail of its output, and SHALL NOT be cached. An install that fails during a gate SHALL be `ESCALATE(infra)` when the candidate lockfile equals the base lockfile (the base installed fine, so the cause is not the agent), and a retryable failure with an excerpt of the output when the lockfile changed.

#### Scenario: Baseline install fails
- **WHEN** the baseline install exits non-zero (for example a private git dependency)
- **THEN** the run is `ESCALATE(infra)`, the log tail is in `run.jsonl`, and no baseline is cached

#### Scenario: Gate install fails with unchanged lockfile
- **WHEN** the lockfile is unchanged and the gate install fails
- **THEN** the run is `ESCALATE(infra)`

#### Scenario: Gate install fails after a lockfile change
- **WHEN** the candidate lockfile names a package that does not resolve and the install fails
- **THEN** the loop receives a retryable failure whose feedback includes an excerpt of the install output

### Requirement: Everything the checks need from the network is fetched in the window
The system SHALL run the whole `install` command inside the network window, including steps that pull container images, and SHALL keep what it fetched available after the window closes. The checks SHALL run with the network closed.

#### Scenario: Image pulled in the window
- **WHEN** `install` pulls `postgres:16` and the window is then closed and the VM restarted
- **THEN** the image is still present and a container started from it without network access runs

#### Scenario: Missing registry host
- **WHEN** a pull needs a host that `network.registries` does not list
- **THEN** the install fails, and the failure reason names the blocked host from the sandbox policy log

#### Scenario: Image not pulled
- **WHEN** a check needs an image that `install` did not pull
- **THEN** the check fails closed (no network) and is judged by S2 like any failing check

### Requirement: Vendored dependencies come from base
Wheels or other dependency files committed in the repo (for example `vendor/`) SHALL be installed from the base commit's copy, never from the candidate's, and the path SHALL be protected so a patch cannot replace them.

#### Scenario: Patch replaces a vendored wheel
- **WHEN** the patch changes `vendor/mcp_control_core-0.1.0-py3-none-any.whl`
- **THEN** the base wheel is restored before install and the restore is reported

### Requirement: Private dependencies without vendoring fail cleanly
When the lockfile has dependencies the VM cannot fetch (for example `ssh://` git sources) and no declared `install` provides them, the install SHALL fail without any credential being passed into the VM, and the baseline SHALL end `ESCALATE(infra)` with the failing command's output tail.

#### Scenario: ssh git dependency
- **WHEN** the lockfile has an `ssh://git@github.com/...` source and the install is plain `uv sync --frozen`
- **THEN** the install fails, no key or token is present in the VM, and the run ends `ESCALATE(infra)`

