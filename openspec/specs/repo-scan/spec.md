# repo-scan Specification

## Purpose
TBD - created by archiving change s8-doctor-and-init. Update Purpose after archive.
## Requirements
### Requirement: Facts come from the base commit
The system SHALL read repository facts from the commit `HEAD` (the tree listing and file contents), not from the working tree, so a report describes what a run will see. The only working-tree read SHALL be a status check of the files that matter (`.harness.yaml`, manifests, `uv.lock`, `AGENTS.md`).

#### Scenario: Working-tree file ignored
- **WHEN** `go.mod` exists only in the working tree
- **THEN** the facts do not list a Go manifest

#### Scenario: Uncommitted edit noticed
- **WHEN** `pyproject.toml` is modified in the working tree and not committed
- **THEN** the facts list it as uncommitted and still describe the committed content

### Requirement: Facts collected
The system SHALL return, as plain data: the base SHA; whether the repository has a commit; the policy state (absent, declared with its checks, or invalid with its errors); the manifests present and their kinds; whether a regular-file `uv.lock` exists; whether `pytest` is in `uv.lock` and any other signs that pytest is the test runner (a `[tool.pytest]` table, `pytest.ini`, `conftest.py`, test files, pytest among the `pyproject.toml` dependencies); git or path dependency sources named in `pyproject.toml` or `uv.lock`; submodules; symlinks; whether `AGENTS.md` exists; Docker files or a `testcontainers` dependency; top-level directories with file counts; and which skips or truncations happened.

#### Scenario: uv project with pytest
- **WHEN** the base has `pyproject.toml` with `[tool.pytest.ini_options]`, a regular-file `uv.lock` that contains `pytest`, and `tests/test_a.py`
- **THEN** the facts show a Python manifest, a lockfile, pytest in the lock and the supporting signs

#### Scenario: pytest only as a dependency
- **WHEN** `pyproject.toml` lists `pytest` as a dependency but `uv.lock` does not contain it
- **THEN** the facts show the sign but not pytest in the lock

#### Scenario: No pytest sign
- **WHEN** nothing in the base mentions pytest and there are no test files
- **THEN** the facts show no pytest signs and pytest is not in the lock

#### Scenario: Git source
- **WHEN** `uv.lock` contains a package with a `git` source
- **THEN** the facts list that package as a git source

#### Scenario: Submodule and symlink
- **WHEN** the tree has a `.gitmodules` file and a mode 120000 entry
- **THEN** the facts list the submodule path and the symlink path

### Requirement: Bounded reading
The system SHALL stop listing the tree after 200,000 entries, SHALL NOT read a manifest or lockfile larger than 1 MiB, and SHALL read at most 50 files, and SHALL record each skip or truncation in the facts.

#### Scenario: Huge lockfile
- **WHEN** `uv.lock` is larger than 1 MiB
- **THEN** it is not read, the facts say so, and the lockfile is still reported as present

#### Scenario: Huge tree
- **WHEN** the tree has more than 200,000 entries
- **THEN** the facts mark the listing truncated

### Requirement: Untrusted content is data
The system SHALL treat file contents as untrusted text: it SHALL NOT execute anything from the repository and SHALL escape or quote repository text it prints.

#### Scenario: Hostile path names
- **WHEN** a directory name contains control characters or backticks
- **THEN** it is shown quoted, with control characters replaced, and nothing runs

