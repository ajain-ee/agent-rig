# harness-init Specification

## Purpose
TBD - created by archiving change s8-doctor-and-init. Update Purpose after archive.
## Requirements
### Requirement: Init proposes, it does not decide
`harness init` SHALL read the base commit and print a proposal: the readiness findings of the repo section as found, each proposed file with its path and content, and the next steps. It SHALL write nothing unless `--write` is given. It SHALL NOT run `git` commands that change the repository.

#### Scenario: Default prints
- **WHEN** `harness init` runs on a supported repo
- **THEN** it prints the proposed `.harness.yaml` and `AGENTS.md`, writes nothing, and exits 0

#### Scenario: Write
- **WHEN** `harness init --write` runs on a supported repo
- **THEN** it creates the files in the working tree, prints the `git add` and `git commit` commands to run, and does not stage or commit anything

### Requirement: Only what can be proved
The system SHALL propose a policy only for a base commit that has `pyproject.toml`, a regular-file `uv.lock` and `pytest` in that lock file (the VM installs only what the lock names). Otherwise it SHALL propose no policy, say why (no lockfile, pytest not in the lock, or a stack the sandbox image cannot run), and exit 1.

#### Scenario: No lockfile
- **WHEN** the base has `pyproject.toml` and no `uv.lock`
- **THEN** no file is proposed and the message says to run `uv lock` and commit it

#### Scenario: pytest not in the lock
- **WHEN** the base has `pyproject.toml` and `uv.lock` but the lock does not contain pytest
- **THEN** no policy is proposed and the message says to add pytest to a dependency group and run `uv lock`

#### Scenario: Only the lock proves it
- **WHEN** the lock contains pytest and there is no `conftest.py`, no `pytest.ini` and no `[tool.pytest]` table
- **THEN** the policy is still proposed

#### Scenario: Unsupported stack
- **WHEN** the base has only `package.json`
- **THEN** no policy is proposed and the message says the sandbox image has no node

### Requirement: The proposed policy
For a supported repo the proposed `.harness.yaml` SHALL contain one check `unit` that runs `uv run --no-sync pytest -q --junitxml=$HARNESS_OUT/unit.xml` with `reports: {junit: unit.xml}`, `install: uv sync --frozen`, and `network.registries` of `pypi.org` and `files.pythonhosted.org`. It SHALL carry a comment saying where each key came from, and SHALL list git sources found in the repository as comments, not as hosts. It SHALL NOT propose `protected`, `generated`, `paths`, `sensors` or `may_change`.

#### Scenario: Supported repo
- **WHEN** init runs on a uv project with pytest
- **THEN** the proposal has exactly those keys

#### Scenario: Git source noted
- **WHEN** `uv.lock` has a git source
- **THEN** the proposal has a comment naming the package and no host for it

### Requirement: The proposal must validate
The system SHALL parse the proposed `.harness.yaml` with the policy parser and validator before showing or writing it, and SHALL treat a proposal that does not validate as an internal error: nothing is printed as a proposal and nothing is written.

#### Scenario: Round trip
- **WHEN** a proposal is committed into the repository
- **THEN** loading the policy at that commit gives a declared policy with the `unit` check and its junit report, and `harness doctor` shows `policy` as declared and `evidence` as clean

### Requirement: AGENTS.md skeleton
When `AGENTS.md` is absent at the base commit and in the working tree, the system SHALL propose one with a header comment, a **Project** section marked TODO, the exact check commands, the top-level directories with file counts (hidden and dependency directories left out), and a **Conventions** section marked TODO. It SHALL NOT describe what the code does.

#### Scenario: Layout from the tree
- **WHEN** the base has `src/` with 12 files and `tests/` with 5
- **THEN** the layout lists `src/` (12 files) and `tests/` (5 files) and nothing about their purpose

#### Scenario: Existing AGENTS.md
- **WHEN** `AGENTS.md` already exists
- **THEN** it is not proposed and the output says it was kept

### Requirement: Never overwrite
The system SHALL NOT overwrite or modify an existing file. If `.harness.yaml` exists at the base commit or in the working tree it SHALL say so, propose nothing for it and point to `harness doctor`; an existing `AGENTS.md` SHALL be skipped while the other file is still handled. Writes SHALL go through the host file-safety module (no symlinks, exclusive creation).

#### Scenario: Policy exists
- **WHEN** `.harness.yaml` is committed
- **THEN** init proposes no policy, mentions `harness doctor`, and exits 1

#### Scenario: Symlink in the way
- **WHEN** `AGENTS.md` is a dangling symlink in the working tree and `--write` runs
- **THEN** nothing is written through it and the output says why

### Requirement: Commit reminder
The output SHALL say that the harness reads policy and `AGENTS.md` from the commit, so the files must be committed before a run, and SHALL print the commands, and, for a repo with uncommitted manifest edits, that init read the committed versions.

#### Scenario: Reminder
- **WHEN** init proposes or writes files
- **THEN** the output includes `git add .harness.yaml AGENTS.md` and a commit command

