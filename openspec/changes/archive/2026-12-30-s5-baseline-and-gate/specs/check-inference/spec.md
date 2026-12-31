## ADDED Requirements

### Requirement: Inferred install step
When no policy file exists, the system SHALL infer an install command from the same fixed table: a base commit with `pyproject.toml` and a regular-file `uv.lock` gives `uv sync --frozen`. It SHALL infer no install command otherwise, and SHALL label the inferred install INFERRED like inferred checks. Language knowledge for installs MUST live in the inference table only.

#### Scenario: uv project
- **WHEN** the base has `pyproject.toml` and `uv.lock`
- **THEN** the inferred policy has install command `uv sync --frozen` and source INFERRED

#### Scenario: pyproject without lockfile
- **WHEN** the base has `pyproject.toml` and no `uv.lock`
- **THEN** no install command is inferred and the check still is

#### Scenario: Lockfile read from base
- **WHEN** a `uv.lock` exists only in the working tree
- **THEN** it is ignored and no install command is inferred

#### Scenario: Not inferable
- **WHEN** the lockfile pins dependencies the VM cannot fetch (private git sources)
- **THEN** inference still produces the same install command, the baseline install fails, and the run ends `ESCALATE(infra)` naming the blocked host; such a repo needs a declared `install`

#### Scenario: Install is part of the cache key
- **WHEN** two inferred policies differ only in their install command
- **THEN** their baseline cache keys differ

## MODIFIED Requirements

### Requirement: Fixed manifest-to-command table
The system SHALL infer checks from a fixed table: `pyproject.toml` gives `uv run pytest -q`, or `uv run --no-sync pytest -q` when an install command is also inferred for it (a lockfile exists), because after the install the network is closed and a plain `uv run` would try to re-sync; `package.json` with a `test` script gives `npm test`; `go.mod` gives `go test ./...`; a `Makefile` with a `test` target gives `make test`; `pom.xml` gives `mvn -q test`. Language knowledge MUST live in this table only.

#### Scenario: Node project
- **WHEN** the base has a `package.json` whose scripts include `test`
- **THEN** a check running `npm test` is inferred

#### Scenario: package.json without test script
- **WHEN** the base has a `package.json` with no `test` script
- **THEN** no check is inferred from it

#### Scenario: Multiple manifests
- **WHEN** the base has `pyproject.toml` and `go.mod`
- **THEN** two inferred checks exist with distinct ids

#### Scenario: Unreadable manifest ignored
- **WHEN** `package.json` is not valid JSON
- **THEN** it yields no check and does not fail the run

#### Scenario: Python project with a lockfile
- **WHEN** the base has `pyproject.toml` and `uv.lock`
- **THEN** the inferred pytest check runs `uv run --no-sync pytest -q`

#### Scenario: Python project without a lockfile
- **WHEN** the base has `pyproject.toml` and no `uv.lock`
- **THEN** the inferred pytest check runs `uv run pytest -q`
