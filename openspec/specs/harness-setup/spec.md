# harness-setup Specification

## Purpose
TBD - created by archiving change s3-sandbox-adapter. Update Purpose after archive.
## Requirements
### Requirement: Setup command
`harness setup` SHALL run a list of checks, print each as pass, warn or fail with a message and a fix hint, and exit 0 when none fail and 1 otherwise.

#### Scenario: All checks pass
- **WHEN** `sbx` is installed, logged in, and `deny-all` is set
- **THEN** every check shows pass and the exit code is 0

#### Scenario: A check fails
- **WHEN** `sbx` is not on PATH
- **THEN** the sbx check fails with an install hint, later `sbx` checks are skipped, and the exit code is 1

### Requirement: sbx installation and version
The command SHALL verify `sbx` is on PATH and read its version, and SHALL warn (not fail) when the version differs from the tested version.

#### Scenario: Different version
- **WHEN** `sbx` reports a version other than 0.57.0 (newer or older)
- **THEN** a warning says the version is untested and setup does not fail

### Requirement: Login and daemon
The command SHALL use structured `sbx diagnose --json` output and fail with a hint when the daemon, virtualization or authentication check does not pass.

#### Scenario: Not logged in
- **WHEN** the authentication check does not pass
- **THEN** setup fails with the hint to run `sbx login`

### Requirement: Deny-all policy
The command SHALL fail with the hint `sbx policy init deny-all` when the global network policy is not initialised to deny-all.

#### Scenario: Policy not initialised
- **WHEN** the global network policy is missing
- **THEN** setup fails with the hint

### Requirement: Smoke test
The command SHALL create a throwaway VM through the adapter, run a trivial command, confirm a stable boot id, and destroy the VM, reporting any failure.

#### Scenario: Smoke test leaves nothing behind
- **WHEN** the smoke test finishes, pass or fail
- **THEN** no `harness-setup-*` VM remains

### Requirement: Leftover VMs
The command SHALL warn about existing `harness-*` VMs and print the command to remove them.

#### Scenario: Orphan found
- **WHEN** a `harness-*` VM exists
- **THEN** setup warns with its name and a removal command

### Requirement: Extensible checks
Setup checks SHALL be registered as independent functions so later stories can add checks (credential, model canary) without changing existing ones.

#### Scenario: Added check runs
- **WHEN** a new check is registered
- **THEN** it runs and is reported alongside the others

