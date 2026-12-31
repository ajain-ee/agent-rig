# writer-vm-reattach Specification

## Purpose
From change writer-vm-idle-restart.

## Requirements
### Requirement: Reattach reads the VM's current boot id
`SandboxAdapter.reattach(handle)` SHALL read the VM's current kernel boot id. It SHALL return the same handle when the id is unchanged, and a handle with the new id when it changed, and SHALL emit `sandbox.reattached` in that case. It SHALL raise `SandboxError` when the id cannot be read or the VM does not exist. It SHALL NOT change what `exec` does with a handle whose id no longer matches.

#### Scenario: Unchanged
- **WHEN** the boot id equals the handle's
- **THEN** the same handle is returned and no event is emitted

#### Scenario: Changed after an idle stop
- **WHEN** the VM was stopped and started again and the boot id differs
- **THEN** a handle with the new id is returned and `sandbox.reattached` is logged

#### Scenario: VM gone or unreadable
- **WHEN** the VM no longer exists, or the id cannot be read
- **THEN** `SandboxError` is raised

#### Scenario: `exec` unchanged
- **WHEN** `exec` is called with the old handle after a restart
- **THEN** it returns `sandbox-died` with "sandbox restarted before the run"

### Requirement: A restarted writer VM is re-proven before it is used
Before a resumed writer session, the loop SHALL reattach the writer VM. If the boot id changed, it SHALL probe the model injector from inside the VM and SHALL check that each `network.registries` host is not reachable, and only then continue with the new handle. If the id did not change it SHALL do neither. Any failure SHALL end the run `ESCALATE(infra)` with a reason naming the failed step.

#### Scenario: Idle restart between sessions
- **WHEN** the gate was red, the writer VM restarted while idle, the injector answers and the registries are closed
- **THEN** the next session runs in the same VM with the new boot id and resumes the same conversation

#### Scenario: No restart
- **WHEN** the boot id is unchanged
- **THEN** no injector probe and no reachability check run

#### Scenario: Injector rule lost
- **WHEN** the VM restarted and the injector probe fails
- **THEN** the run ends `ESCALATE(infra)` and the reason says the VM cannot reach the model injector

#### Scenario: Install window open
- **WHEN** the VM restarted and a registry host is reachable
- **THEN** the run ends `ESCALATE(infra)` and the reason names the host

#### Scenario: Two idle restarts
- **WHEN** the VM idles and restarts before the second and again before the third session
- **THEN** each is re-proven and accepted

#### Scenario: Restart during a session
- **WHEN** the VM restarts while a session runs
- **THEN** the session ends `died` and the run ends `ESCALATE(infra)` as before
