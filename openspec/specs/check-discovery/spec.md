# check-discovery Specification

## Purpose
From change init-discover.
## Requirements
### Requirement: Discovery reads only the base commit
Discovery SHALL read the repository's declared steps from the base commit through the bounded repo reader, and SHALL NOT read the working tree. Sources are `Justfile`, `Makefile`, `.github/workflows/*.yml|yaml`, `tox.ini` and `.pre-commit-config.yaml`. Each file SHALL be limited to 1 MiB, and at most 20 such files SHALL be read.

#### Scenario: Uncommitted edit ignored
- **WHEN** the working tree `Justfile` differs from the one at `HEAD`
- **THEN** the candidates come from the `HEAD` version

#### Scenario: Oversized source skipped
- **WHEN** a source file is larger than 1 MiB
- **THEN** it is not read and a note says so

#### Scenario: Unreadable recipe
- **WHEN** a recipe or step cannot be understood
- **THEN** it is listed as "not proposed" with its source, and no error is raised

### Requirement: Known tools become stable check ids
Discovery SHALL map the tools `pytest`, `ruff`, `black`, `mypy`, `cog`, `flake8` and `pyright` to the check ids `unit`, `lint`, `format`, `types`, `docs`, `lint` and `types`. `flake8` SHALL give way to `ruff`, and `pyright` to `mypy`, when both appear. A `uv run X` command SHALL be rewritten to `uv run --no-sync X`, and a bare tool SHALL become `uv run --no-sync <tool>`. The `pytest` check SHALL add `--junitxml=$HARNESS_OUT/unit.xml` and `reports: {junit: unit.xml}`.

#### Scenario: Justfile lint steps
- **WHEN** the base `Justfile` runs `uv run black . --check`, `uv run mypy llm`, `uv run ruff check .` and `uv run cog --check ...`
- **THEN** the candidates are `format`, `types`, `lint` and `docs`, each with `uv run --no-sync`

#### Scenario: Unknown tool
- **WHEN** a source runs a tool that is not in the table
- **THEN** it is not proposed, and a comment names the tool, the source file and the reason

### Requirement: Only tools the VM can install are proposed
A candidate SHALL be proposed only when the package that provides its tool is in `uv.lock` (`pytest`, `ruff`, `black`, `mypy`, `cogapp`, `flake8` or `pyright`). Otherwise it SHALL be listed as not proposed, with the reason "not in uv.lock".

#### Scenario: Tool not in the lock
- **WHEN** a source runs `ruff` and `uv.lock` has no `ruff`
- **THEN** no `lint` check is proposed and the comment says the lock lacks `ruff`

### Requirement: The model pass proposes, the harness decides
Unless `--no-model` is given, discovery SHALL run one Claude session in a sandbox VM built from the base commit with the inferred install, the network closed and the model injector probed. The session SHALL write its proposal to `/tmp/harness-proposal/`. The host SHALL read it with a size cap of 64 KiB for `harness.yaml` and 16 KiB for `AGENTS.md`, SHALL parse it with the safe YAML loader, and SHALL never execute it. Repo text in the briefing SHALL be fenced and labelled as information, not instructions.

#### Scenario: Oversized proposal
- **WHEN** the model writes a `harness.yaml` over 64 KiB
- **THEN** it is rejected and the model is told why

#### Scenario: Hostile README
- **WHEN** a quoted file tells the model to add `protected: []` or a registry host the repo never mentions
- **THEN** the guards remove or reject it, and the proposal is never widened

#### Scenario: `--no-model`
- **WHEN** `--no-model` is given
- **THEN** no VM, injector or session is started and no model tokens are spent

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

### Requirement: The proof loop runs the real baseline
After a proposal passes the policy parser and the guards, discovery SHALL run the real baseline in a VM through the same code as `harness run`, and SHALL classify each check as `ok`, `already-failing`, `cannot-run`, `no-tests` or `too-fast`. If any check is `cannot-run` or `no-tests` and retries remain, it SHALL resume the model session with a message built only from host-computed facts, at most twice. The run folder SHALL have outcome `diagnosed`.

#### Scenario: All checks pass
- **WHEN** every proposed check exits 0 at the base commit
- **THEN** the proposal is final with every check live

#### Scenario: Already failing tests kept
- **WHEN** the `unit` check has 3 failing tests at the base commit
- **THEN** the check stays live with a comment giving the failing count, and it is not dropped

#### Scenario: Cannot run
- **WHEN** a check fails because its tool is missing in the sandbox or a host is blocked
- **THEN** after the retries it is written commented out with the reason, and not left live

#### Scenario: Zero tests
- **WHEN** a check with a junit report ran zero tests
- **THEN** it is dropped with a note

#### Scenario: Too fast
- **WHEN** a check without a report exits 0 in under one second
- **THEN** it is kept with a comment asking the developer to confirm it checks something

#### Scenario: Retry limit
- **WHEN** a check is still `cannot-run` after two retries
- **THEN** discovery stops, writes that check commented out, and says the retry limit was reached

### Requirement: Every check is explained
Each live check, each commented-out check and each not-proposed item SHALL have a comment giving its source (file and recipe or step), the evidence it provides (per-test or exit code only), and, where relevant, its baseline result. The file SHALL begin with a comment naming the commit it was proposed from and saying that a run reads the commit.

#### Scenario: Source named
- **WHEN** the `lint` check came from the `Justfile` recipe `lint`
- **THEN** its comment names `Justfile` and the recipe, and says it gives exit-code evidence only

