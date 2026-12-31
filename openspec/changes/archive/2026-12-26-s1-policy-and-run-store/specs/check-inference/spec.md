## ADDED Requirements

### Requirement: Inference only without a policy file
The system SHALL infer checks only when the base commit has no `.harness.yaml`.

#### Scenario: Declared policy wins
- **WHEN** the base has `.harness.yaml` and a `pyproject.toml`
- **THEN** no checks are inferred

#### Scenario: Missing policy
- **WHEN** the base has no `.harness.yaml` and has a `pyproject.toml`
- **THEN** a pytest check is inferred

### Requirement: Fixed manifest-to-command table
The system SHALL infer checks from a fixed table: `pyproject.toml` gives `uv run pytest -q`; `package.json` with a `test` script gives `npm test`; `go.mod` gives `go test ./...`; a `Makefile` with a `test` target gives `make test`; `pom.xml` gives `mvn -q test`. Language knowledge MUST live in this table only.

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
