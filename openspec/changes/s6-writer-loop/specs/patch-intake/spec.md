## MODIFIED Requirements

### Requirement: The patch is untrusted
The system SHALL treat a patch from a writer VM as hostile input and SHALL validate it on the host before any part of it reaches a gate VM. A rejected patch SHALL raise a rejection with the reason and a kind: `agent` for something the agent did and can undo (a symlink, a submodule change, a path outside the repo, an executable bit with no opt-in), `size` for a patch over the size cap, and `apply` for a patch that does not apply to the base commit. The caller decides what each kind means for the run (S6: `agent` is retryable, `size` is a limit, `apply` is infrastructure).

#### Scenario: Symlink in the patch
- **WHEN** the patch adds a symlink
- **THEN** it is rejected with a reason naming the path and kind `agent`

#### Scenario: Submodule change
- **WHEN** the patch changes a submodule entry
- **THEN** it is rejected with kind `agent`

#### Scenario: Path outside the repo
- **WHEN** the patch names a path that resolves outside the repo root (for example with `..`)
- **THEN** it is rejected; the kind is `agent` when intake's own path check fires and `apply` when `git apply` refuses the path first (it does today, and the writer's extraction cannot produce such a path)

#### Scenario: Executable bit
- **WHEN** the patch sets the executable bit on a file that no `may_change` opt-in covers
- **THEN** it is rejected with kind `agent`

#### Scenario: Too large
- **WHEN** the patch is larger than the size cap
- **THEN** it is rejected with kind `size`

#### Scenario: Does not apply
- **WHEN** the patch does not apply to the base commit
- **THEN** it is rejected with kind `apply`

## ADDED Requirements

### Requirement: Intake reports whether anything changed
The intake result SHALL expose the changed paths after restoration, so a caller can tell that a patch is effectively empty (no paths, or every path restored from base).

#### Scenario: Only a protected path
- **WHEN** the patch changes only `conftest.py`
- **THEN** the changed paths are empty and `restored` is `["conftest.py"]`

#### Scenario: Empty patch
- **WHEN** the patch is empty
- **THEN** the changed paths are empty and nothing is restored
