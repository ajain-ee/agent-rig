## ADDED Requirements

### Requirement: Adapter interface
The system SHALL define a sandbox adapter interface with create, exec, copy in, copy out of a named file, destroy, state, policy log and destroy-by-prefix, and SHALL provide one implementation over the `sbx` CLI.

#### Scenario: Core lifecycle
- **WHEN** a VM is created, a command is run, and the VM is destroyed through the adapter
- **THEN** each step succeeds and the VM no longer appears in `sbx ls`

#### Scenario: Backend is replaceable
- **WHEN** a different class implements the interface
- **THEN** callers use it without importing `sbx`-specific code

### Requirement: Capability declaration and check
The adapter SHALL declare its capabilities, and the system SHALL provide a check that raises an error naming every missing capability from a required set, which callers map to `ESCALATE(infra)`.

#### Scenario: All required capabilities present
- **WHEN** the `sbx` adapter is checked against own-kernel, egress-allowlist and per-sandbox-network
- **THEN** the check passes

#### Scenario: Missing capability named
- **WHEN** an adapter lacks a required capability
- **THEN** the error lists that capability by name and the run is not started with a weaker gate

#### Scenario: Subscription credential injection is not declared
- **WHEN** the `sbx` adapter's capabilities are read
- **THEN** subscription-credential-injection is absent

### Requirement: Naming and write-ahead logging
Every VM SHALL be named `harness-<run id>-<role>[-<n>]`, and the system SHALL log the name to the run log before creating the VM and again after creation and after destruction.

#### Scenario: Name logged before create
- **WHEN** `sbx create` fails or the process is killed during create
- **THEN** `run.jsonl` already contains the intended VM name

### Requirement: Never reuse or remove a VM we did not create
`create` SHALL refuse a name that already exists, and SHALL remove only a VM it created itself, including after a failed create.

#### Scenario: Name already exists
- **WHEN** a VM with the requested name already exists
- **THEN** create fails with a clear error and the existing VM is left running

#### Scenario: Partial VM after a failed create
- **WHEN** `sbx create` fails but leaves a VM that did not exist before
- **THEN** that VM is removed

### Requirement: Idempotent destruction and cleanup
Destroy SHALL succeed when the VM is already gone, SHALL run on error and on interrupt, and the system SHALL remove all VMs matching a name prefix on request.

#### Scenario: Destroy twice
- **WHEN** destroy is called twice for the same VM
- **THEN** both calls succeed

#### Scenario: Interrupt during a run
- **WHEN** the run is interrupted by SIGINT after a VM was created
- **THEN** the VM is destroyed before the process exits

#### Scenario: Orphan cleanup
- **WHEN** VMs named `harness-*` exist from an earlier crashed run
- **THEN** destroy-by-prefix removes them and returns their names

### Requirement: Per-sandbox network rules and policy log
`create` SHALL accept a list of allowed network resources applied to that VM only, before any exec, and the adapter SHALL return the per-VM policy log.

#### Scenario: Blocked host is logged
- **WHEN** a VM with no allow rules requests a host
- **THEN** the request is refused and the host appears as blocked in the VM's policy log

#### Scenario: Allow applies to one VM
- **WHEN** a host is allowed for VM A
- **THEN** VM B still cannot reach it

### Requirement: Lifecycle events
The system SHALL record `sandbox.creating`, `sandbox.created`, `sandbox.destroyed` and `sandbox.destroy_failed` events in `run.jsonl`.

#### Scenario: Events present
- **WHEN** a VM is created and destroyed within a run
- **THEN** the three events appear in order with the VM name

#### Scenario: Failed destroy is recorded
- **WHEN** destroy fails for a reason other than "not found"
- **THEN** `sandbox.destroy_failed` is logged with the VM name and the error, and the error is raised
