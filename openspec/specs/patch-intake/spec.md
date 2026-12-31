# patch-intake Specification

## Purpose
TBD - created by archiving change s5-baseline-and-gate. Update Purpose after archive.
## Requirements
### Requirement: The patch is untrusted
The system SHALL treat a patch from a writer VM as hostile input and SHALL validate it on the host before any part of it reaches a gate VM. A rejected patch SHALL end the run `ESCALATE(infra)` with the reason.

#### Scenario: Symlink in the patch
- **WHEN** the patch adds a symlink
- **THEN** it is rejected with a reason naming the path

#### Scenario: Submodule change
- **WHEN** the patch changes a submodule entry
- **THEN** it is rejected

#### Scenario: Path outside the repo
- **WHEN** the patch names a path that resolves outside the repo root (for example with `..`)
- **THEN** it is rejected

#### Scenario: Executable bit
- **WHEN** the patch sets the executable bit on a file that no `may_change` opt-in covers
- **THEN** it is rejected

### Requirement: Untracked files are part of the patch
The patch extraction SHALL stage untracked files before diffing, so new tests and new modules are included.

#### Scenario: New file
- **WHEN** the writer adds `tests/test_new.py` without staging it
- **THEN** the extracted patch contains it

### Requirement: Protected paths are restored from base
The system SHALL, before every gate, restore from the base commit the default protected paths (`.harness.yaml`, `.claude/`, CI configs, test-runner config such as `pytest.ini` and `conftest.py`, `sitecustomize.py`, `*.pth`, build files, and any `vendor/` directory of vendored dependencies) and the policy's `protected` entries, SHALL remove a protected file that exists only in the candidate, and SHALL report every restored path. A path opted in through `may_change` SHALL NOT be restored and SHALL produce a reported finding.

#### Scenario: Agent edits conftest.py
- **WHEN** the patch modifies `conftest.py`
- **THEN** the gate runs with the base `conftest.py` and the report lists it as restored

#### Scenario: Agent adds a protected file
- **WHEN** the patch adds a `pytest.ini` that the base does not have
- **THEN** it is absent in the gate VM and is reported as restored

#### Scenario: Vendored dependency replaced
- **WHEN** the patch modifies a file under `vendor/`
- **THEN** the base file is restored and reported

#### Scenario: Opt-in
- **WHEN** the task passes `--may-change` for a protected path and the patch changes it
- **THEN** the change reaches the gate and a finding is reported

### Requirement: Secret scan
The system SHALL run gitleaks on the patch on the host and SHALL pass each hit to S2 as a description (rule and location) without the secret value.

#### Scenario: Key in the diff
- **WHEN** the patch adds an AWS key
- **THEN** `Evidence.secrets` holds a description such as `aws-key at src/a.py:12` and no value

### Requirement: Diff size
The system SHALL compute the diff size excluding lockfiles and the policy's `generated` paths and return it with the intake result for the loop's limit.

#### Scenario: Large lockfile change
- **WHEN** the patch changes 5,000 lines of `uv.lock` and 20 lines of source
- **THEN** the reported diff size counts 20 lines

### Requirement: Host writes are safe
The system SHALL store each gate's patch as `patch-<n>.diff` and its intake record (tree SHA, restored paths, findings, secrets, diff size) as `intake-<n>.json` in the run folder, using the host file-safety module and never overwriting an existing file.

#### Scenario: Symlinked run folder
- **WHEN** the run folder path contains a symlink
- **THEN** the write is refused

