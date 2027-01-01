## MODIFIED Requirements

### Requirement: Install is an explicit phase before checks
The system SHALL run the policy's setup step (the `install` command or the `recipe.setup` script) in the VM as its own step before any check runs, after the prelude and with the tree copied as `window-inputs` specifies. Checks SHALL NOT be relied on to install dependencies. When no setup step is declared or inferred, the phase SHALL be skipped and the checks SHALL run with the network closed.

#### Scenario: Install runs first
- **WHEN** a gate runs a policy that has a setup step and two checks
- **THEN** the setup step finishes before either check starts

#### Scenario: No install command
- **WHEN** the policy has no setup step and none is inferred
- **THEN** no network rule is opened and the checks run directly

#### Scenario: Prelude first
- **WHEN** a setup step runs
- **THEN** the prelude has finished before it starts

### Requirement: Lockfile change is reported, not blocked
When the candidate changes a declared install input (a file matching `recipe.window_inputs`, relative to the project root), or, when the policy declares none, a lockfile from the fallback list, the system SHALL report a non-blocking `lockfile-changed` finding whose message names the changed input, and SHALL NOT escalate for that reason alone. A failed install after such a change SHALL be mapped as retryable, as before.

#### Scenario: Agent adds a dependency
- **WHEN** the patch changes `uv.lock` and the policy declares no window inputs
- **THEN** the result carries a `lockfile-changed` finding and the status is decided by the checks

#### Scenario: Declared input changed
- **WHEN** the policy declares `window_inputs: ["**/pom.xml"]` and the patch changes `core/pom.xml`
- **THEN** the result carries a `lockfile-changed` finding naming `core/pom.xml`

#### Scenario: Declared inputs replace the fallback
- **WHEN** the policy declares `window_inputs: [go.mod]` and the patch changes only `go.sum`
- **THEN** no `lockfile-changed` finding is produced for it

#### Scenario: Install fails after an input change
- **WHEN** a declared input changed and the gate's setup step fails
- **THEN** the failure is retryable with an excerpt, not infra

## ADDED Requirements

### Requirement: Blocked hosts are named after a failed check
After the window has closed and the VM has restarted, the system SHALL record which hosts the sandbox log shows as blocked. When a check then fails, breaks or produces no report, and the log shows further blocked attempts, the system SHALL name those hosts (excluding sandbox-internal aliases and loopback) in the failure text as evidence that the recipe may be incomplete. It SHALL NOT change the verdict on that basis.

#### Scenario: Check tried a host
- **WHEN** a check fails and the log shows `proxy.example.org` blocked after the window closed
- **THEN** the failure text names `proxy.example.org`

#### Scenario: Internal aliases excluded
- **WHEN** the only new blocked entries are `*.docker.internal` or loopback
- **THEN** the failure text names no host

#### Scenario: Passing check
- **WHEN** a check passes while the log shows a blocked attempt
- **THEN** the verdict is unchanged
