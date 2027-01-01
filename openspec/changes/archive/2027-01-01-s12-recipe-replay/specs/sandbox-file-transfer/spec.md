## MODIFIED Requirements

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
