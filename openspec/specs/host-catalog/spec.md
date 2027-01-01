# host-catalog Specification

## Purpose
TBD - created by archiving change s13a-host-catalog. Update Purpose after archive.
## Requirements
### Requirement: The catalog is a host-level file that a repository cannot influence
The system SHALL read the host catalog from `hosts.yaml` under the store root (`$HARNESS_HOME`, default `~/.harness`). No repository file, policy key, recipe script or command-line argument SHALL name, replace or extend the catalog. The system SHALL read the file without following a symlink and SHALL refuse a file over 64 KiB.

#### Scenario: Default location
- **WHEN** `HARNESS_HOME` is unset
- **THEN** the catalog is read from `~/.harness/hosts.yaml`

#### Scenario: Store root from the environment
- **WHEN** `HARNESS_HOME` is `/srv/harness`
- **THEN** the catalog is read from `/srv/harness/hosts.yaml`

#### Scenario: Repository cannot point to a catalog
- **WHEN** a policy contains a `network.catalog` key or a `hosts.yaml` file is committed in the repository
- **THEN** the policy key is rejected as unknown, the committed file is never read, and the host-level catalog decides

#### Scenario: Symlink refused
- **WHEN** `hosts.yaml` is a symlink
- **THEN** the catalog is treated as invalid and no host is approved

#### Scenario: Oversized file
- **WHEN** `hosts.yaml` is larger than 64 KiB
- **THEN** the catalog is treated as invalid and no host is approved

### Requirement: The catalog is strictly validated
The catalog SHALL be a mapping with `version` (the integer `1`) and `hosts` (a list). Each entry SHALL have `host` and `ecosystem`, and MAY have `risk`. The system SHALL reject unknown keys at any level, duplicate hosts (compared case-insensitively), and duplicate YAML keys or aliases. A host SHALL be lowercase, SHALL be a name or a name with a port, and SHALL NOT end with a dot. A wildcard SHALL be allowed only as a leading `*.` followed by a name of at least two labels. A bare `*`, a wildcard over a single label such as `*.com`, and a `*` anywhere else SHALL be rejected. `ecosystem` SHALL be a lowercase label, and `risk` SHALL be one of a closed set that contains `multi-tenant`. An invalid catalog SHALL approve no host, and the error SHALL name the key or entry at fault.

#### Scenario: Valid catalog
- **WHEN** the file has `version: 1` and an entry `{host: pypi.org, ecosystem: python}`
- **THEN** it loads and `pypi.org` is approved

#### Scenario: Unknown key
- **WHEN** an entry has a key `methods`
- **THEN** the catalog is invalid and the error names `methods`

#### Scenario: Wrong version
- **WHEN** the file has `version: 2`
- **THEN** the catalog is invalid and the error says which versions are supported

#### Scenario: Bare wildcard
- **WHEN** an entry has `host: "*"`
- **THEN** the catalog is invalid, and no host is approved

#### Scenario: Wildcard over a top-level domain
- **WHEN** an entry has `host: "*.com"`
- **THEN** the catalog is invalid

#### Scenario: Wildcard in the middle
- **WHEN** an entry has `host: "a*b.example.com"`
- **THEN** the catalog is invalid

#### Scenario: Trailing dot
- **WHEN** an entry has `host: "pypi.org."`
- **THEN** the catalog is invalid

#### Scenario: Duplicate host
- **WHEN** two entries name `PyPI.org` and `pypi.org`
- **THEN** the catalog is invalid and the error names the duplicate

#### Scenario: Missing ecosystem
- **WHEN** an entry has `host` but no `ecosystem`
- **THEN** the catalog is invalid and the error names the entry

#### Scenario: Unknown risk tag
- **WHEN** an entry has `risk: sketchy`
- **THEN** the catalog is invalid and the error lists the allowed tags

#### Scenario: YAML alias
- **WHEN** the file uses a YAML alias
- **THEN** the catalog is invalid

### Requirement: Hosts are matched exactly
The system SHALL approve a policy host only when its lowercased text equals the text of a catalog entry. A wildcard entry SHALL approve only a policy host written as that same wildcard. An entry without a port SHALL NOT approve a host written with a port, and an entry with a port SHALL NOT approve a host written without one.

#### Scenario: Exact match
- **WHEN** the catalog has `pypi.org` and the policy lists `pypi.org`
- **THEN** the host is approved

#### Scenario: Case-insensitive
- **WHEN** the catalog has `pypi.org` and the policy lists `PyPI.org`
- **THEN** the host is approved

#### Scenario: Wildcard does not cover a name
- **WHEN** the catalog has `*.gradle.org` and the policy lists `plugins.gradle.org`
- **THEN** the host is not approved

#### Scenario: Wildcard approves itself
- **WHEN** the catalog has `*.gradle.org` and the policy lists `*.gradle.org`
- **THEN** the host is approved

#### Scenario: Port is part of the host
- **WHEN** the catalog has `registry.example.org` and the policy lists `registry.example.org:8443`
- **THEN** the host is not approved

### Requirement: No catalog means no window
When the policy has a setup step and lists hosts, the system SHALL approve a host only if a valid catalog lists it. A missing, unreadable or invalid catalog SHALL approve no host. There SHALL be no fallback that opens the hosts the policy lists. The system SHALL read the catalog only when a window would open, so a policy with no hosts or no setup step does not need one, and is not affected by an invalid one.

#### Scenario: No catalog file
- **WHEN** the policy lists `pypi.org` and `hosts.yaml` does not exist
- **THEN** no host is approved, no window opens, and the failure says the catalog is missing and gives its path

#### Scenario: Invalid catalog
- **WHEN** the policy lists `pypi.org` and the catalog fails validation
- **THEN** no host is approved and the failure says the catalog is invalid and why

#### Scenario: Policy with no hosts
- **WHEN** the policy lists no hosts and there is no catalog
- **THEN** the run proceeds with no window and no catalog is read

#### Scenario: Hosts but no setup step
- **WHEN** the policy lists hosts but has no `install` and no `recipe.setup`
- **THEN** no window would open, so no catalog is read

### Requirement: Hosts are checked before any VM exists, on every path
The system SHALL check the policy's hosts against the catalog when it builds the environment specification, before any VM is created, for the baseline, the gate, the writer VM and discovery's proof alike. When any host is not approved, the system SHALL NOT call the sandbox to open a window for any host of that specification, and SHALL end the run naming every unapproved host. A cached baseline SHALL NOT let a run skip the check.

#### Scenario: One unapproved host blocks the whole window
- **WHEN** the policy lists `pypi.org` and `evil.example` and only `pypi.org` is approved
- **THEN** the system never opens a window for `pypi.org` either, and the failure names `evil.example`

#### Scenario: Sandbox never asked
- **WHEN** a host is not approved
- **THEN** the sandbox adapter's `allow_network` is never called

#### Scenario: Cached baseline
- **WHEN** a baseline for the same recipe is cached and the catalog no longer approves a host
- **THEN** the run still ends `ESCALATE(host-not-approved)`

#### Scenario: Gate and writer
- **WHEN** the catalog stops approving a host after the baseline passed
- **THEN** the gate and the writer VM also refuse to start and name the host

#### Scenario: Discovery proof
- **WHEN** discovery's proof needs a window for a host the catalog does not approve
- **THEN** no window opens and the proof stops with that host named

### Requirement: The window refuses an unchecked specification
The system SHALL refuse to open a network window for an environment specification that was not checked against the catalog. A specification SHALL be marked as checked only by the function that builds it from the policy. The default SHALL be unchecked.

#### Scenario: Specification built by hand
- **WHEN** a caller builds an environment specification directly with hosts and asks for it to be prepared
- **THEN** preparation fails before any window opens, with an error that says the hosts were not checked against the catalog

#### Scenario: Specification with no hosts
- **WHEN** an unchecked specification lists no hosts
- **THEN** it is prepared as before, because no window would open

### Requirement: A denial ends the run as `host-not-approved`
When any host is not approved, the run SHALL end `ESCALATE(host-not-approved)`. The detail SHALL name every unapproved host and the catalog path, and SHALL say whether the catalog is missing, invalid or lacks the host. It SHALL include the entries to add, rendered by one shared function that `doctor` and `init` also use, with a placeholder for the ecosystem that the reader must replace.

#### Scenario: Report names the hosts
- **WHEN** a run is denied for `evil.example`
- **THEN** `report.md` shows `ESCALATE(host-not-approved)`, names `evil.example` and the catalog path, and shows the entry to add

#### Scenario: Not labelled as a policy error
- **WHEN** a run is denied
- **THEN** the reason is not `bad-policy`

#### Scenario: Same text everywhere
- **WHEN** the denial message, `doctor` and `init` each print the entries for the same hosts
- **THEN** the YAML is identical

### Requirement: The catalog decision is not part of the baseline cache key
The system SHALL NOT add the catalog, or its approvals, to the baseline cache key.

#### Scenario: Unrelated host added
- **WHEN** an unrelated host is added to the catalog
- **THEN** existing cached baselines are still found

### Requirement: `doctor` reports the catalog without contacting the network
`harness doctor` SHALL report, from files only: whether the catalog exists, and whether it parses; each host of the repository's policy that is not approved, with the entries to add and the catalog path; each approved host in use that has the `multi-tenant` risk tag, with a statement that the window is a mitigation and not a guarantee; and whether the catalog file is writable by group or others. A host the catalog does not approve SHALL be reported as a warning that a run would end `ESCALATE(host-not-approved)`.

#### Scenario: Missing catalog
- **WHEN** the repository's policy lists hosts and `hosts.yaml` does not exist
- **THEN** `doctor` says the catalog is missing, gives the path and prints the entries to add

#### Scenario: One host missing
- **WHEN** the policy lists `pypi.org` and `files.pythonhosted.org` and the catalog has only the first
- **THEN** `doctor` names `files.pythonhosted.org` as not approved

#### Scenario: Multi-tenant host in use
- **WHEN** a policy host is approved with `risk: multi-tenant`
- **THEN** `doctor` lists it and says a window on it can carry data out

#### Scenario: Catalog writable by others
- **WHEN** `hosts.yaml` has mode `0666`
- **THEN** `doctor` warns that others can change the approved hosts

#### Scenario: No network use
- **WHEN** `doctor` runs the catalog report
- **THEN** it makes no network connection and creates no VM

### Requirement: Kit hosts are listed and their coverage is stated
`harness doctor` SHALL list the sandbox kit hosts that stay reachable after a window closes and that the catalog cannot change: `api.anthropic.com`, `claude.com`, `platform.claude.com`, `bridge.claudeusercontent.com`, `downloads.claude.ai`, `mcp-proxy.anthropic.com`, `deb.debian.org:80` and `dhi.io:80`. The list SHALL have one source in the code. `doctor` SHALL state that the closed-network probe checks the hosts the window opened and does not check the kit hosts.

#### Scenario: Kit hosts shown
- **WHEN** `doctor` runs
- **THEN** its output lists the eight kit hosts and says they cannot be edited

#### Scenario: Probe coverage stated
- **WHEN** `doctor` describes the closed-network probe
- **THEN** it says the probe covers the opened hosts and not the kit hosts

#### Scenario: Catalog cannot approve or remove a kit host
- **WHEN** the catalog lists `api.anthropic.com`
- **THEN** it is loaded like any host, it changes nothing about the kit rules, and `doctor` still lists it as a kit host

### Requirement: `init` prints the entries and never writes the catalog
`harness init` SHALL print the catalog path and the entries the proposed policy needs, and SHALL NOT create or change `hosts.yaml` or anything under the store root's `hosts/` directory.

#### Scenario: Entries printed
- **WHEN** `init` proposes a policy with `pypi.org` and `files.pythonhosted.org`
- **THEN** its output shows the catalog path and entries for both hosts

#### Scenario: Catalog untouched
- **WHEN** `init` runs and `hosts.yaml` exists with other content
- **THEN** the file is byte-for-byte unchanged afterwards

#### Scenario: No catalog created
- **WHEN** `init` runs and `hosts.yaml` does not exist
- **THEN** it does not exist afterwards

