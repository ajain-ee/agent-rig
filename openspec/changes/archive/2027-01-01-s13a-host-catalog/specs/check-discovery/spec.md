## MODIFIED Requirements

### Requirement: Guards on the proposal
The proposal SHALL contain only the keys `checks`, `install`, `network` (with only `registries`) and `root`. Any other top-level key SHALL make the proposal invalid. A check whose command is `true`, `:`, `exit 0`, only `echo`, or ends with `|| true` or `; true` SHALL be rejected. A `pytest` check that uses `-k`, `--deselect`, `--ignore`, `--ignore-glob`, `--lf` or `-x` SHALL be kept with a warning comment naming the flag. A registry host that the host catalog does not approve SHALL be dropped with a note that names it. Being a default host, or being named in a source file, SHALL NOT keep a host. With no catalog every host SHALL be dropped, and the note SHALL say where the catalog goes and what to add. A proposal SHALL contain at most 8 checks.

#### Scenario: Forbidden key
- **WHEN** the proposal contains `protected: [tests/]`
- **THEN** it is invalid and the message says which key is not allowed

#### Scenario: Trivial command
- **WHEN** a check runs `ruff check . || true`
- **THEN** the check is rejected and the model is told why

#### Scenario: Test exclusion warned
- **WHEN** the unit check runs `pytest -k "not slow"`
- **THEN** the check is kept and a comment says the command skips tests because of `-k`

#### Scenario: Hostile source names its own host
- **WHEN** a source file names `evil.example` and the proposal lists it under `network.registries`
- **THEN** the host is dropped with a note naming it, because the catalog does not approve it

#### Scenario: Default host not in the catalog
- **WHEN** the proposal lists `pypi.org` and the catalog does not approve it
- **THEN** the host is dropped with a note, and the proposal carries no hosts it could not use

#### Scenario: No catalog
- **WHEN** no catalog exists
- **THEN** the proposal has no hosts, and a note gives the catalog path and the entries to add
