# check-inference Specification

## Purpose
TBD - created by archiving change s1-policy-and-run-store. Update Purpose after archive.
## Requirements
### Requirement: Inference only without a policy file
The system SHALL infer checks only when the base commit has no `.harness.yaml`.

#### Scenario: Declared policy wins
- **WHEN** the base has `.harness.yaml` and a `pyproject.toml`
- **THEN** no checks are inferred

#### Scenario: Missing policy
- **WHEN** the base has no `.harness.yaml` and has a `pyproject.toml`
- **THEN** a pytest check is inferred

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

### Requirement: Manifests are read from the base commit
The system SHALL read manifests from the base commit, not the working tree.

#### Scenario: Working-tree manifest ignored
- **WHEN** a `go.mod` exists only in the working tree
- **THEN** no Go check is inferred

### Requirement: Inferred checks are labelled and exit-code only
The system SHALL label inferred checks INFERRED, and give them no junit report, no coverage report and no `run_subset`.

#### Scenario: Label
- **WHEN** a check is inferred
- **THEN** its source is INFERRED and the log and report say so

#### Scenario: No reports
- **WHEN** a pytest check is inferred
- **THEN** its `CheckSpec` has `junit=None`, `coverage=None` and `has_run_subset=False`

### Requirement: Nothing inferable escalates
The system SHALL end the run as `ESCALATE(no-checks)` when no policy file exists and no check can be inferred, and the report SHALL say what the owner can declare.

#### Scenario: Empty repo
- **WHEN** the base has no policy and no recognised manifest
- **THEN** the run ends `ESCALATE(no-checks)` and `report.md` is written with guidance

### Requirement: Inferred install step
When no policy file exists, the system SHALL infer an install command from the same fixed table: a base commit with `pyproject.toml` and a regular-file `uv.lock` gives `uv sync --frozen`. It SHALL infer no install command otherwise, and SHALL label the inferred install INFERRED like inferred checks. An inferred install SHALL also carry the registries its tool needs (`pypi.org` and `files.pythonhosted.org` for `uv sync --frozen`), so the install window opens; with no inferred install there are no registries. Language knowledge for installs and their registries MUST live in the inference table only.

#### Scenario: uv project
- **WHEN** the base has `pyproject.toml` and `uv.lock`
- **THEN** the inferred policy has install command `uv sync --frozen`, source INFERRED, and network registries `pypi.org` and `files.pythonhosted.org`

#### Scenario: pyproject without lockfile
- **WHEN** the base has `pyproject.toml` and no `uv.lock`
- **THEN** no install command and no registries are inferred and the check still is

#### Scenario: Lockfile read from base
- **WHEN** a `uv.lock` exists only in the working tree
- **THEN** it is ignored and no install command is inferred

#### Scenario: Not inferable
- **WHEN** the lockfile pins dependencies the VM cannot fetch (private git sources)
- **THEN** inference still produces the same install command, the baseline install fails, and the run ends `ESCALATE(infra)` naming the blocked host; such a repo needs a declared `install`

#### Scenario: Install is part of the cache key
- **WHEN** two inferred policies differ only in their install command
- **THEN** their baseline cache keys differ

#### Scenario: The install window opens for an inferred install
- **WHEN** a run uses an inferred policy with the uv install
- **THEN** the install runs with `pypi.org` and `files.pythonhosted.org` allowed, the network is closed again afterwards, and the baseline install no longer fails with a blocked-host error for those two hosts

