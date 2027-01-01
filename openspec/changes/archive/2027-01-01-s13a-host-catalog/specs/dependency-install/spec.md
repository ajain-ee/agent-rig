## MODIFIED Requirements

### Requirement: Network window for install only
The system SHALL allow only the policy's `network.registries` for the duration of the install command, and only when every one of those hosts is approved by the host catalog (spec `host-catalog`). It SHALL NOT open a window for a host the catalog does not approve. When it ends (whether it succeeded or not) the system SHALL remove those rules, SHALL restart the VM so that no process or connection from the window survives, and SHALL verify from inside the VM that a registry host is no longer reachable. If the check cannot confirm the network is closed, the run SHALL end `ESCALATE(infra)` before any check runs.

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

#### Scenario: Unapproved host is never opened
- **WHEN** the policy lists `pypi.org` and `evil.example` and the catalog approves only `pypi.org`
- **THEN** no window is opened for either host, the run ends before any VM is created, and the failure names `evil.example`

#### Scenario: Unlisted host stays blocked while a window is open
- **WHEN** a window is open for the approved hosts and the VM tries to reach a host that is in neither the policy nor the catalog
- **THEN** the attempt is blocked and appears in the policy log
