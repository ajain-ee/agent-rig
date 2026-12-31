## ADDED Requirements

### Requirement: Install key
The system SHALL accept an optional top-level `install` key holding one command string, validate its type, and expose it on the loaded policy. An empty or non-string value SHALL be a validation error naming `install`.

#### Scenario: Declared install
- **WHEN** a valid file sets `install: "uv sync --frozen"`
- **THEN** the loaded policy exposes that command

#### Scenario: Wrong type
- **WHEN** `install` is a list
- **THEN** loading fails with a type error naming `install`

#### Scenario: Several steps
- **WHEN** `install` is `"uv sync --frozen && docker pull postgres:16"`
- **THEN** it is kept as one command and run as a whole inside the network window

#### Scenario: Absent install
- **WHEN** the file has no `install` key
- **THEN** the loaded policy has no install command and no install is inferred for a declared policy

### Requirement: Project root
The system SHALL accept an optional top-level `root` key: a relative path inside the repo (default `.`), with no `..` and no absolute path. The install command and checks SHALL run from it, and the lockfile and manifests SHALL be read under it. The whole repository SHALL still be copied into the VM.

#### Scenario: Nested project
- **WHEN** a valid file sets `root: backend`
- **THEN** `install` and every check run in `backend/` and the lockfile is read from `backend/uv.lock`

#### Scenario: Files outside the root are present
- **WHEN** a check reads `deploy/db-roles.sql` from the repo root
- **THEN** the file is in the VM

#### Scenario: Escaping root rejected
- **WHEN** `root` is `../x` or `/etc`
- **THEN** loading fails with an error naming `root`

## MODIFIED Requirements

### Requirement: Validate all keys, act on checks and may_change
The system SHALL validate and preserve `sandbox`, `network`, `protected`, `generated`, `paths`, `sensors`, `install` and `root` as typed data. It SHALL act on `checks`, `may_change`, `install`, `root`, `network.registries`, `protected` and `generated`, and SHALL NOT yet act on `sandbox`, `paths` or `sensors`.

#### Scenario: Other keys kept
- **WHEN** a valid file sets `protected: [extra/**]`
- **THEN** the loaded policy exposes `protected` as `["extra/**"]`

#### Scenario: Acted-on keys reach the gate
- **WHEN** a valid file sets `network: { registries: [pypi.org] }` and `generated: [src/api/**]`
- **THEN** the gate opens only `pypi.org` during install and excludes `src/api/**` from the diff size
