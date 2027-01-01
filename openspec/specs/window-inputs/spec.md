# window-inputs Specification

## Purpose
TBD - created by archiving change s12-recipe-replay. Update Purpose after archive.
## Requirements
### Requirement: Only declared inputs are in the VM while the window is open
When the policy declares `recipe.window_inputs` and a network window will open, the system SHALL copy into the VM only the regular files that match those patterns (relative to the project root, inside the repo, at most 2,000 files) before the window opens, and SHALL NOT copy any other tree file until the window is closed and the network is confirmed closed.

#### Scenario: Manifests only
- **WHEN** the policy declares `window_inputs: [package.json, package-lock.json]` and the tree has 400 source files
- **THEN** during the window the VM's tree directory holds only those two files

#### Scenario: Rest of the tree after the window
- **WHEN** the window has closed, the VM has restarted and every window host is confirmed unreachable
- **THEN** the system copies the whole tree into the VM's tree directory

#### Scenario: Window not confirmed closed
- **WHEN** a window host is still reachable after the restart
- **THEN** the run ends `ESCALATE(infra)` and the rest of the tree is never copied

#### Scenario: Hidden files keep their rule
- **WHEN** hidden files exist
- **THEN** they are copied only after the window is confirmed closed, as before

### Requirement: No declared inputs means the whole tree
When `window_inputs` is absent, or when no window opens (the policy lists no registries), the system SHALL copy the whole tree first, as before.

#### Scenario: Absent key
- **WHEN** the policy declares no `window_inputs`
- **THEN** the whole tree is copied before the window opens

#### Scenario: No window
- **WHEN** `window_inputs` is declared and `network.registries` is empty
- **THEN** the whole tree is copied first and no staging happens

### Requirement: Declared patterns are confined
The system SHALL reject a `window_inputs` pattern that is empty, absolute, contains `..` or a backslash, or matches more than 2,000 files at the base commit, naming the pattern. Symlinks and submodule entries SHALL NOT be staged.

#### Scenario: Escaping pattern
- **WHEN** a pattern is `../secrets/*`
- **THEN** loading fails naming the pattern

#### Scenario: Too broad
- **WHEN** a pattern matches 5,000 files at the base commit
- **THEN** the run fails before any VM is created, naming the pattern and the count

#### Scenario: Symlink input
- **WHEN** a matching entry is a symlink
- **THEN** it is not copied in either stage

### Requirement: A tree file wins over a recipe rewrite
When the whole tree is copied after the window, a file that exists in both the VM and the tree SHALL end with the tree's content. A file only the setup step created SHALL remain.

#### Scenario: Recipe rewrote an input
- **WHEN** the setup step rewrote a declared input and the tree is then copied
- **THEN** the VM's file has the tree's content

#### Scenario: Recipe created a file
- **WHEN** the setup step created a directory of installed dependencies
- **THEN** it is still present after the tree is copied

### Requirement: Insufficient inputs fail loudly
If the declared inputs are not enough for the setup step, the system SHALL report it as a failed install (mapped like any failed install), not as a silent success.

#### Scenario: Missing manifest
- **WHEN** the setup step needs a file that was not declared and exits non-zero
- **THEN** the install fails and its failure text is recorded

