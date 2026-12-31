## ADDED Requirements

### Requirement: Agent image on create
`create` SHALL accept an `agent` argument with the allowed values `shell` (default) and `claude`, and SHALL create the VM with that built-in agent and no workspace mount. Any other value SHALL be refused before any `sbx` call, so a kit reference (a directory, ZIP, git or OCI reference) cannot be passed through.

#### Scenario: Default is shell
- **WHEN** `create` is called without `agent`
- **THEN** `sbx create --name N shell` is used, as before

#### Scenario: Claude writer VM
- **WHEN** `create` is called with `agent="claude"`
- **THEN** `sbx create --name N claude` is used with no path, and `claude --version` runs in the VM

#### Scenario: Kit reference refused
- **WHEN** `create` is called with `agent="git+https://example.com/kit"` or any value outside the allowed set
- **THEN** it raises before running `sbx`, and no VM is created

#### Scenario: Agent recorded
- **WHEN** a VM is created with `agent="claude"`
- **THEN** the `sandbox.creating` event in `run.jsonl` names the agent
