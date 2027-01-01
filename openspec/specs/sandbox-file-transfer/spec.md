# sandbox-file-transfer Specification

## Purpose
TBD - created by archiving change s3-sandbox-adapter. Update Purpose after archive.
## Requirements
### Requirement: Copy out named files only
The adapter SHALL copy out one named file at a time into a fresh empty host directory with mode 0700, and SHALL NOT copy directories out of a VM. Names MUST be plain file names with no path separators or `..`.

#### Scenario: Declared report copied
- **WHEN** a declared report exists in the VM output directory
- **THEN** its bytes are returned

#### Scenario: Missing file
- **WHEN** a declared report does not exist
- **THEN** the result is none, not an error

#### Scenario: Unsafe name refused
- **WHEN** a requested name contains `/` or `..`
- **THEN** the request is refused before any copy

### Requirement: Host verification of copied files
After copying, the system SHALL check on the host, without following symlinks, that the file is a regular file no larger than the size cap, and SHALL delete and refuse anything else.

#### Scenario: Symlink planted in the VM
- **WHEN** the VM's report file is a symlink to a host path
- **THEN** no file content from that host path is returned, nothing remains in the destination directory, and the reason is recorded

#### Scenario: Oversized file
- **WHEN** the VM's report file is larger than the cap
- **THEN** the file is deleted from the host and the result is none with a reason

#### Scenario: Directory in place of a file
- **WHEN** the named path is a directory in the VM
- **THEN** the result is none with a reason

### Requirement: Copy in
The adapter SHALL copy host files or directories into the VM with `sbx cp`, and a host symlink SHALL NOT cause host file content to appear in the VM. Copying a directory into a destination that already exists SHALL add the files it holds and overwrite same-named ones, and SHALL NOT remove files that are only in the destination.

#### Scenario: Host symlink in copied directory
- **WHEN** a directory containing a symlink to a host file is copied in
- **THEN** the VM does not contain the host file's content

#### Scenario: Second copy adds files
- **WHEN** a directory holding `a` is copied to `/work` and later a directory holding `a` and `b` is copied to `/work`
- **THEN** `/work` holds the second copy's `a` and `b`

#### Scenario: Destination-only files survive
- **WHEN** a file exists only in the destination directory and a second copy arrives
- **THEN** that file is still present

### Requirement: Failures are surfaced
A failed copy SHALL raise a typed error carrying the `sbx` exit code and message, and SHALL NOT return partial content.

#### Scenario: Copy from a missing sandbox
- **WHEN** the VM does not exist
- **THEN** a typed error is raised

