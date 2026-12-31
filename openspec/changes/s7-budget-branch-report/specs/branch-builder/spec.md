## ADDED Requirements

### Requirement: The branch is exactly what was gated
The system SHALL build the branch from the stored `patch-<last_verified>.diff` and the base commit by running the same intake as the gate (same protected, generated and may-change settings), and SHALL stop when the resulting tree SHA differs from the `tree_sha` in `intake-<last_verified>.json`.

#### Scenario: Tree matches
- **WHEN** the rebuilt tree SHA equals the recorded one
- **THEN** the branch commit's tree is that tree and its only parent is the base commit

#### Scenario: Protected path restored
- **WHEN** the patch changed `conftest.py` and the gate restored it from base
- **THEN** the branch does not contain the change to `conftest.py`

#### Scenario: Tree differs
- **WHEN** the rebuilt tree SHA differs from the recorded one
- **THEN** no branch is created and the run ends `ESCALATE(infra)` with both SHAs in the detail

### Requirement: The host's repository is not disturbed
The system SHALL create the branch only by adding objects and one ref under `refs/heads/harness/`. It SHALL NOT change `HEAD`, the index, the working tree, any other ref or any git configuration, and SHALL NOT read the writer VM's `.git`. Git SHALL run with global and system configuration, hooks and attribute processing disabled.

#### Scenario: Dirty working tree
- **WHEN** the user's working tree has uncommitted edits
- **THEN** after the run the edits, `HEAD` and the index are unchanged

#### Scenario: Hook present
- **WHEN** the repository has a `post-commit` or `reference-transaction` hook
- **THEN** the hook is not run

### Requirement: Branch name
The system SHALL name the branch `harness/<slug>` where the slug comes from the first line of the task (lowercase ASCII, other runs replaced by `-`, trimmed, at most 40 characters, `task` when empty) and SHALL check the name with `git check-ref-format`. When the ref exists it SHALL retry once with the last 8 hex characters of the run ID appended, and SHALL NOT overwrite or move an existing ref.

#### Scenario: Simple task
- **WHEN** the task is "Rate limit login"
- **THEN** the branch is `harness/rate-limit-login`

#### Scenario: Name taken
- **WHEN** `harness/rate-limit-login` already exists
- **THEN** the branch is `harness/rate-limit-login-<8 hex>` and the old ref is unchanged

#### Scenario: Both taken
- **WHEN** both names exist
- **THEN** no branch is created and the run ends `ESCALATE(infra)`

#### Scenario: Hostile task text
- **WHEN** the task contains `..`, spaces, a leading dash, control characters or non-ASCII text
- **THEN** the slug contains only `a-z`, `0-9` and `-` and the ref name is valid

### Requirement: Commit contents
The system SHALL write a commit with a fixed identity (`harness <harness@localhost>`), a date taken from the run's start time, and a message made of the first line of the task (control characters removed, at most 72 characters), a blank line, and the lines `Run: <run-id>`, `Verdict: <verdict>` and `Gated tree: <tree_sha>`. Text written by the agent SHALL NOT appear in the message.

#### Scenario: Message
- **WHEN** a branch is built for run `20261230T120000Z-ab12cd34` with verdict `PASS`
- **THEN** the message ends with those three lines and the commit's author and committer are `harness <harness@localhost>`

### Requirement: Branch failures
The system SHALL end the run `ESCALATE(infra)` and keep the patch when the object copy or the ref update fails, and SHALL leave no partial ref behind.

#### Scenario: Ref update fails
- **WHEN** the ref cannot be created
- **THEN** the run ends `ESCALATE(infra)` and no `refs/heads/harness/` entry from this run exists
