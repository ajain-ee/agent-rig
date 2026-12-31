# check-execution Specification

## Purpose
TBD - created by archiving change s3-sandbox-adapter. Update Purpose after archive.
## Requirements
### Requirement: Run result shape
`exec` SHALL return `exit_code` (or none), `run_state` (`exited`, `timed-out` or `sandbox-died`), `duration`, separately captured `stdout` and `stderr`, and a `truncated` flag, matching the S2 verdict engine contract.

#### Scenario: Normal exit
- **WHEN** a command prints to stdout and stderr and exits 3
- **THEN** the result has exit code 3, state `exited`, and the two streams in separate fields

#### Scenario: Notice does not pollute stdout
- **WHEN** `sbx` prints its "sandbox started" notice
- **THEN** it appears in stderr and stdout holds only the command's output

### Requirement: Timeout enforced inside the VM
Every command SHALL run under an in-VM `timeout` with a kill grace period, so the whole process tree ends at the limit. Killing the host client SHALL NOT be the timeout mechanism.

#### Scenario: Command exceeds the limit
- **WHEN** a command runs longer than the limit
- **THEN** its processes (including children) no longer exist in the VM and the state is `timed-out`

#### Scenario: Process ignores TERM
- **WHEN** a command traps TERM and the grace period passes
- **THEN** it is killed and the state is `timed-out`

#### Scenario: Hung client backstop
- **WHEN** the `sbx exec` client has not returned by the hard deadline
- **THEN** the adapter kills it, stops the VM and reports `timed-out`

### Requirement: Run state from facts, not exit codes
The adapter SHALL record the VM's kernel boot id after creation, read it before and after every exec, and report `sandbox-died` when a read fails or the id differs. It SHALL NOT run a command on a VM whose boot id changed.

#### Scenario: Inner exit 125 is a normal exit
- **WHEN** a command exits 125 and the boot id is unchanged
- **THEN** the state is `exited` with exit code 125

#### Scenario: Inner exit 127 is a normal exit
- **WHEN** a command exits 127 and the boot id is unchanged
- **THEN** the state is `exited` with exit code 127

#### Scenario: VM stopped mid-run
- **WHEN** the VM is stopped while a command runs
- **THEN** the state is `sandbox-died`, not `exited`, even though the exit code is 143

#### Scenario: VM removed mid-run
- **WHEN** the VM is removed while a command runs
- **THEN** the state is `sandbox-died`

#### Scenario: No exec on a restarted VM
- **WHEN** the VM was stopped between two execs
- **THEN** the second exec reports `sandbox-died` and the command is not run

#### Scenario: Probe failure
- **WHEN** the boot id read fails
- **THEN** the state is `sandbox-died`

### Requirement: Timeout classification
The adapter SHALL report `timed-out` only when the exit code is 124 or 137 and the measured elapsed time is at least the limit.

#### Scenario: Genuine timeout
- **WHEN** a command is killed by the in-VM timeout
- **THEN** the state is `timed-out`

#### Scenario: Early exit 124 is not a timeout
- **WHEN** a command exits 124 well before the limit
- **THEN** the state is `exited` with exit code 124

### Requirement: Bounded output
The adapter SHALL cap each captured stream, keep draining past the cap so the command cannot block, and set `truncated`.

#### Scenario: Output flood
- **WHEN** a command writes far more than the cap to stdout
- **THEN** the result holds at most the cap, `truncated` is true, and the run finishes normally

