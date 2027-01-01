# harness-doctor Specification

## Purpose
TBD - created by archiving change s8-doctor-and-init. Update Purpose after archive.
## Requirements
### Requirement: Doctor command and layers
`harness doctor` SHALL print a readiness report in sections, cheapest first: machine, repo, and (with `--baseline`) baseline. Each line SHALL carry a status (`pass`, `warn`, `fail`, `skip`), a message, and for `warn` and `fail` a fix hint. It SHALL end with a one-line next step. It SHALL exit 0 when no line failed, 1 when any failed, and 2 for a usage error. It SHALL NOT spend model tokens.

#### Scenario: Everything fine
- **WHEN** the machine checks pass and the repo has a declared policy with per-test reports
- **THEN** no line fails, the exit code is 0 and the next step says the repo is ready

#### Scenario: A failure
- **WHEN** any line fails
- **THEN** the exit code is 1 and the next step names the first failing fix

#### Scenario: Outside a repository
- **WHEN** the command runs outside a git repository
- **THEN** the machine section still prints, the repo section shows `git` failing, and the exit code is 1

### Requirement: Machine layer reuses setup
The machine section SHALL run the checks of `harness setup` that are marked cheap (everything except the VM smoke test and the model canary), and SHALL run all of them with `--full`. Dependencies between checks SHALL behave as in `setup`.

#### Scenario: Default is cheap
- **WHEN** `harness doctor` runs without `--full`
- **THEN** no VM is created and no model call is made

#### Scenario: Full
- **WHEN** `harness doctor --full` runs
- **THEN** it runs the same checks as `harness setup`

### Requirement: Repo findings
The repo section SHALL report these findings with stable ids: `git`, `uncommitted`, `policy`, `checks`, `evidence`, `stack`, `install`, `lockfile`, `sources`, `structure`, `briefing`, `docker`, `size`, with the statuses and triggers in the design (D5). Each `warn` or `fail` SHALL name what is wrong and one concrete fix.

#### Scenario: Uncommitted policy
- **WHEN** `.harness.yaml` exists only in the working tree
- **THEN** `uncommitted` warns that a run reads the commit only and says to commit it

#### Scenario: Invalid policy
- **WHEN** the committed `.harness.yaml` has an unknown key
- **THEN** `policy` fails and lists the validation errors

#### Scenario: No checks
- **WHEN** there is no policy and no manifest the harness knows
- **THEN** `checks` fails and suggests `harness init`

#### Scenario: Inferred checks
- **WHEN** checks are inferred
- **THEN** `checks` warns that evidence is exit-code only and a run can at best be `PASS-WITH-FINDINGS`

#### Scenario: Inferred pytest check without pytest in the lock
- **WHEN** the inferred check runs pytest and `uv.lock` does not contain pytest
- **THEN** `checks` warns that the install will not provide pytest and the baseline will fail

#### Scenario: Declared check without a report
- **WHEN** a declared check has no `reports.junit`
- **THEN** `evidence` warns and shows the flag and the `reports` line to add

#### Scenario: Node check
- **WHEN** a check runs `npm test`
- **THEN** `stack` fails because the sandbox image has no node

#### Scenario: Wrapped command
- **WHEN** a check runs `env CI=1 uv run --no-sync pytest -q` or `.venv/bin/pytest -q`
- **THEN** the tool is judged from the real program (`pytest` from the project, which the install provides), not from `env` or `uv`

#### Scenario: Go check
- **WHEN** a check runs `go test ./...`
- **THEN** `stack` fails because the sandbox image has no `go`

#### Scenario: Tool not in the table
- **WHEN** a check runs `bazel test //...` and the image table does not list `bazel`
- **THEN** `stack` warns that the tool is not verified in the image

#### Scenario: Install without registries
- **WHEN** a declared policy has `install` and no `network.registries`
- **THEN** `install` warns that the install runs with the network closed unless it works offline

#### Scenario: pyproject without a lockfile
- **WHEN** the base has `pyproject.toml` and no `uv.lock`
- **THEN** `lockfile` warns and says to run `uv lock` and commit it

#### Scenario: Git dependency
- **WHEN** `uv.lock` has a git source
- **THEN** `sources` warns that a private repository cannot be cloned in the VM and names the package

#### Scenario: No AGENTS.md
- **WHEN** the base has no `AGENTS.md`
- **THEN** `briefing` warns that the agent gets only the task and suggests `harness init`

#### Scenario: Docker
- **WHEN** the base has a `docker-compose.yml`
- **THEN** `docker` notes that image pulls need the Docker Hub hosts in `network.registries`

### Requirement: Baseline layer
`harness doctor --baseline` SHALL run the same baseline as a run, in a VM and with the real baseline cache, and SHALL NOT start the model injector or a writer. It SHALL run only when the machine layer has no failure and no repo finding that would stop a run. It SHALL create a run folder and end it with outcome `diagnosed` and a report that lists the findings. It SHALL print one line for the install, one per check (exit status, duration, evidence quality), one for tests already failing at base, and one saying the baseline is cached for the next run.

#### Scenario: Baseline passes
- **WHEN** the install and every check succeed at base
- **THEN** each check shows pass with its evidence quality and the next run reuses the cached baseline

#### Scenario: Install fails
- **WHEN** the install fails
- **THEN** the install line fails with the output excerpt and the blocked hosts, and no check lines are shown

#### Scenario: Tests already failing
- **WHEN** a check runs and some tests fail at base
- **THEN** a warning gives the count and says a gate compares against them

#### Scenario: Baseline infrastructure error
- **WHEN** a check report is missing or unparseable
- **THEN** the baseline line fails with the engine's message and nothing is cached

#### Scenario: Skipped when a run could not start
- **WHEN** the machine layer has a failure
- **THEN** the baseline layer is skipped with the reason and no VM is created

#### Scenario: Cache reuse
- **WHEN** a baseline for the same base commit, policy, install and tool versions is cached
- **THEN** the baseline layer reports it as cached and creates no VM

### Requirement: Doctor does not change the repository
The system SHALL NOT write to the repository or its working tree, and SHALL NOT run any command from the repository outside the sandbox.

#### Scenario: Read only
- **WHEN** `harness doctor` runs
- **THEN** `git status` is unchanged and no file in the working tree was written

