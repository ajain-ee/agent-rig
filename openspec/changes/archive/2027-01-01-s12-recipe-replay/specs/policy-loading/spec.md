## ADDED Requirements

### Requirement: Recipe key
The system SHALL accept an optional top-level `recipe` mapping with the keys `setup` (a relative file path), `window_inputs` (a list of non-empty glob strings), `fingerprint` (a list of at most 8 non-empty command strings) and `notes` (a string of at most 2,000 characters). An unknown key, a wrong type, a path that is absolute or contains `..` or a backslash, or a limit exceeded SHALL be a validation error naming the key.

#### Scenario: Valid recipe
- **WHEN** a valid file declares `recipe: {setup: .harness/setup.sh, window_inputs: [go.mod, go.sum], fingerprint: ["go version"]}`
- **THEN** the loaded policy exposes those values

#### Scenario: Unknown recipe key
- **WHEN** the mapping has a key other than the four
- **THEN** loading fails naming `recipe.<key>`

#### Scenario: Wrong type
- **WHEN** `window_inputs` is a string
- **THEN** loading fails with a type error naming `recipe.window_inputs`

#### Scenario: Escaping setup path
- **WHEN** `setup` is `../x.sh` or `/etc/x`
- **THEN** loading fails naming `recipe.setup`

#### Scenario: Absent recipe
- **WHEN** the file has no `recipe` key
- **THEN** the policy behaves as before

### Requirement: Setup and install are exclusive
The system SHALL reject a policy that declares both `install` and `recipe.setup`, naming both keys.

#### Scenario: Both declared
- **WHEN** a file declares `install: "make deps"` and `recipe: {setup: s.sh}`
- **THEN** loading fails naming `install` and `recipe.setup`

#### Scenario: Only one declared
- **WHEN** a file declares only one of them
- **THEN** loading succeeds

### Requirement: The recipe script is a protected path
The system SHALL add the `recipe.setup` path to the loaded policy's protected paths, and a `may_change` pattern SHALL NOT remove it. `window_inputs` SHALL NOT be added to the protected paths.

#### Scenario: Candidate edits the script
- **WHEN** a candidate patch changes the file named by `recipe.setup`
- **THEN** it is handled as a protected-path change, exactly like a change to `.harness.yaml`

#### Scenario: may_change does not unprotect
- **WHEN** `may_change` contains a pattern that matches the script
- **THEN** the script is still protected

#### Scenario: Lockfile stays changeable
- **WHEN** a candidate changes a declared window input
- **THEN** it is not a protected-path change
