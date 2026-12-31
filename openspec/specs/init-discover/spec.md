# init-discover Specification

## Purpose
From change init-discover.

## Requirements
### Requirement: `init --discover` is opt-in
`harness init` without `--discover` SHALL behave as before and SHALL start no VM and spend no tokens. `harness init --discover` SHALL run discovery. `--no-model` SHALL limit discovery to the deterministic pass. `--budget USD` SHALL cap the model pass in estimated dollars, with a default of 1.

#### Scenario: Plain init unchanged
- **WHEN** `harness init` runs without `--discover`
- **THEN** it prints the static proposal and starts no VM

#### Scenario: Budget cap
- **WHEN** the model pass reaches the budget
- **THEN** discovery stops, keeps what it has, and says the budget was reached

#### Scenario: Machine not ready
- **WHEN** the machine layer of `doctor` has a failure and a VM is needed
- **THEN** discovery stops before any VM is created and names the failing check, and `--no-model` still works

### Requirement: Output is a proposal
Discovery SHALL print the proposed `.harness.yaml` (and `AGENTS.md` only when absent at the base commit), a summary table of each check with its source and baseline result, the cost, the run folder, and the next steps. It SHALL write nothing unless `--write` is given. With `--write` it SHALL create the files in the working tree, SHALL NOT overwrite an existing file, and SHALL NOT run git.

#### Scenario: Default prints
- **WHEN** `harness init --discover` finishes
- **THEN** the working tree is unchanged and the summary is shown

#### Scenario: Write
- **WHEN** `harness init --discover --write` finishes
- **THEN** `.harness.yaml` exists in the working tree, nothing is staged or committed, and the commit commands are printed

#### Scenario: Policy already exists
- **WHEN** `.harness.yaml` exists at the base commit or in the working tree
- **THEN** discovery refuses, says to run `harness doctor`, and exits 1

### Requirement: Existing AGENTS.md is never changed
Discovery SHALL propose `AGENTS.md` only when it is absent at the base commit and in the working tree. The proposed text SHALL be limited to what the repo's own files show, SHALL be at most 16 KiB, and SHALL begin with a comment saying it was proposed by the harness for review.

#### Scenario: AGENTS.md present
- **WHEN** the base commit has `AGENTS.md`
- **THEN** only `.harness.yaml` is proposed and a note says the existing file was kept

### Requirement: Exit codes
Exit code SHALL be 0 when a proposal was produced with at least one live check, 1 when none could be produced or a policy already exists, and 2 for a usage or internal error. A proposal that fails its own validation SHALL never be printed or written.

#### Scenario: No live check
- **WHEN** every candidate is commented out or not proposed
- **THEN** the exit code is 1 and the reasons are printed

#### Scenario: Invalid proposal
- **WHEN** the final proposal fails the policy parser
- **THEN** it is not shown or written, and the exit code is 2
