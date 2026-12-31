## ADDED Requirements

### Requirement: Per-sandbox network rules can be removed
The adapter SHALL provide `revoke_network(handle, resources)` that removes previously added per-sandbox allow rules from a running VM, SHALL treat an already-absent rule as success, and SHALL log a `sandbox.network_revoked` event. It SHALL NOT remove global rules.

#### Scenario: Rule removed
- **WHEN** `revoke_network` is called for a resource allowed at create
- **THEN** a new connection to that resource from the VM fails and the policy log shows it blocked

#### Scenario: Idempotent
- **WHEN** `revoke_network` is called twice for the same resource
- **THEN** the second call succeeds

#### Scenario: Global rule untouched
- **WHEN** `revoke_network` is called
- **THEN** the global `deny-all` rule is unchanged

### Requirement: Network rules can be added after create
The adapter SHALL provide `allow_network(handle, resources)` for opening a window on an existing VM, with the same rule form as `create(network_allow=...)`.

#### Scenario: Window opened after create
- **WHEN** `allow_network` is called on a running VM
- **THEN** the resource becomes reachable before the next exec and is removable with `revoke_network`

### Requirement: Restart a VM and re-record its boot id
The adapter SHALL provide `restart(handle)` that stops the VM, starts it again, reads the new kernel boot id, returns a new handle carrying it (handles are immutable) and logs `sandbox.restarted`. The VM's disk SHALL be preserved and no per-sandbox network rule SHALL be added. After a `restart` the returned handle SHALL be used for later execs, and the old handle SHALL report `sandbox-died`; a boot id change at any other time SHALL still be reported `sandbox-died`.

#### Scenario: Restart ends running processes
- **WHEN** a background process holds a connection to an allowed host and `restart` is called after the rule is removed
- **THEN** the process no longer exists and the connection is gone

#### Scenario: Disk and rules persist
- **WHEN** `restart` returns
- **THEN** files written before it are present and a request to a host whose rule was removed is still blocked

#### Scenario: Restart is not a death
- **WHEN** an exec follows `restart`
- **THEN** its run state is `exited` (not `sandbox-died`)

#### Scenario: Unannounced restart
- **WHEN** the VM restarts without `restart` being called
- **THEN** the next exec reports `sandbox-died`

### Requirement: Copied-in files are owned by the exec user
The adapter or its caller SHALL be able to set ownership of a copied-in tree to the VM's exec user as root (`chown -R` through an exec as root), because copied files keep the host numeric uid.

#### Scenario: Install can write into a copied tree
- **WHEN** a project directory is copied in and ownership is normalised
- **THEN** the exec user can create files and directories in it
