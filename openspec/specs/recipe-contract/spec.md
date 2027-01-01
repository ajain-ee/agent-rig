# recipe-contract Specification

## Purpose
TBD - created by archiving change s12-recipe-replay. Update Purpose after archive.
## Requirements
### Requirement: The setup script is read from the base commit
The system SHALL read the recipe's setup script with `git` from the base commit, never from the working tree, and SHALL accept it only when the path is a regular file at the base commit (not a symlink, not a submodule) of at most 256 KiB. Any other state SHALL fail policy loading with an error naming the path.

#### Scenario: Working tree differs
- **WHEN** the working tree's `.harness/setup.sh` differs from the base commit's
- **THEN** the base commit's bytes are the ones staged and run

#### Scenario: Script missing at base
- **WHEN** `recipe.setup` names a path that does not exist at the base commit
- **THEN** the run ends `ESCALATE(policy)` naming the path

#### Scenario: Script is a symlink
- **WHEN** the path is a symlink at the base commit
- **THEN** loading fails and the link target is not read

#### Scenario: Script too large
- **WHEN** the script is larger than 256 KiB
- **THEN** loading fails naming the path and the limit

### Requirement: The script is staged outside the tree
The system SHALL copy the script into a directory owned by the VM's exec user that is outside the project tree and outside the tree's copy destination, and SHALL run it from there. The copy of the script that is in the tree (which in a gate holds the candidate's version) SHALL NOT be executed.

#### Scenario: Candidate edits the script
- **WHEN** a candidate's tree contains a different `.harness/setup.sh` than the base commit
- **THEN** the gate VM runs the base commit's script

#### Scenario: Staged location
- **WHEN** a setup script runs
- **THEN** its staged path is not under the VM's tree directory

### Requirement: The script runs unread
The system SHALL run the setup script from the project workdir, directly when its first line starts with `#!` (after making it executable) and with `sh` otherwise. It SHALL NOT add shell options, wrap, rewrite or inspect the script. A non-zero exit SHALL fail the install; a zero exit SHALL NOT be treated as proof that the environment is complete.

#### Scenario: Shebang script
- **WHEN** the script starts with `#!/bin/bash`
- **THEN** it is run directly and is interpreted by that interpreter

#### Scenario: Plain script
- **WHEN** the script has no `#!` line
- **THEN** it is run with `sh`

#### Scenario: Script exits non-zero
- **WHEN** the script exits 1
- **THEN** the install is a failure and is mapped like a failed `install` command

#### Scenario: Script exits zero but the environment is incomplete
- **WHEN** the script exits 0 and a check later cannot run offline
- **THEN** the check's failure is reported and the script's exit code is not offered as evidence

### Requirement: Recipe digest
The system SHALL compute a recipe digest as the SHA-256 of a canonical document holding the effective setup step (the script bytes, or the `install` string), the window inputs, the fingerprint commands and the prelude version. The digest SHALL change when any of those change and SHALL NOT change with `notes`.

#### Scenario: Script bytes change
- **WHEN** one byte of the script differs
- **THEN** the digest differs

#### Scenario: Notes change
- **WHEN** only `recipe.notes` differs
- **THEN** the digest is the same

#### Scenario: Install line recipe
- **WHEN** a policy uses only `install: "uv sync --frozen"`
- **THEN** it has a digest computed from that string, the empty inputs and the prelude version

### Requirement: Baseline, gate and writer replay the same recipe
The system SHALL build the environment specification in one place from the policy and the base commit, and the baseline, the gate and the writer VM SHALL all use that specification, so that they run the same setup step with the same prelude, window rules and probes. The same function SHALL check the policy's `network.registries` against the host catalog, before any VM exists, and SHALL raise a recipe error naming the hosts that are not approved.

#### Scenario: Same digest everywhere
- **WHEN** a run performs a baseline, a gate and a writer VM setup
- **THEN** all three record the same recipe digest

#### Scenario: Install-only policy
- **WHEN** the policy has only `install:`
- **THEN** every VM runs that command exactly as before, plus the prelude

#### Scenario: Unapproved host is a recipe error
- **WHEN** the specification is built for a policy with a host the catalog does not approve
- **THEN** a recipe error is raised that names the host, and no specification is returned

#### Scenario: Every path checks
- **WHEN** the baseline, the gate, the writer VM and discovery's proof each need a specification
- **THEN** each one goes through the same check, and none of them can open a window for an unapproved host

