# gate-run Specification

## Purpose
TBD - created by archiving change s5-baseline-and-gate. Update Purpose after archive.
## Requirements
### Requirement: Fresh verifier VM per gate
The system SHALL run each gate in a new VM named `harness-<run id>-verifier-<n>`, containing a clean checkout of the base commit with the validated patch applied and protected paths restored. It SHALL destroy the VM after the gate, on error and on interrupt.

#### Scenario: One VM per gate
- **WHEN** two gates run in one run
- **THEN** two distinct VMs are created, and the first is destroyed before the second is created or at the latest when the run ends

#### Scenario: Interrupt
- **WHEN** the run is interrupted during a gate
- **THEN** the verifier VM is destroyed

### Requirement: Evidence comes only from named files and the exec result
The system SHALL build each check's outcome from the adapter's `ExecResult` and the raw bytes of the check's declared report files copied out one file at a time. It SHALL clear every location matching the declared report patterns before the check runs, and SHALL NOT read any other VM output as evidence.

#### Scenario: Report copied out
- **WHEN** a check declares `junit: unit.xml`
- **THEN** only `$HARNESS_OUT/unit.xml` is copied out and passed to `build_outcome` as bytes

#### Scenario: Pattern expansion
- **WHEN** a check declares `junit: ["target/surefire-reports/TEST-*.xml"]`
- **THEN** each matching file under the project root is copied out one at a time and all are merged

#### Scenario: Stale report cleared
- **WHEN** old files match the pattern and the check writes none
- **THEN** the outcome carries no report

#### Scenario: Absent report
- **WHEN** a declared report is not in the VM
- **THEN** the outcome carries no report and the verdict rules decide between a broken check and infra

### Requirement: Per-check timeout from baseline
The system SHALL pass each check a timeout derived from its baseline duration, bounded by a floor and a ceiling, and SHALL use a fixed default when the check has no baseline duration. The adapter enforces the timeout; the gate chooses it.

#### Scenario: Slow check
- **WHEN** a check's baseline duration is 60 s
- **THEN** its gate timeout is the configured multiple of 60 s, within the floor and ceiling

#### Scenario: Timeout is red
- **WHEN** a check times out in the gate but not in the baseline
- **THEN** S2 treats it as red

### Requirement: Flake re-run in a fresh VM
The system SHALL call S2's `plan_reruns` after the first run, re-run exactly the returned checks once in another fresh VM prepared the same way, and pass the re-run outcomes to `judge`.

#### Scenario: Flaky failure
- **WHEN** a test fails in the first run and passes in the re-run
- **THEN** `judge` reports a flaky finding and the status is not red for that test

#### Scenario: No failures to re-run
- **WHEN** `plan_reruns` returns no checks
- **THEN** no second VM is created

### Requirement: Old tests against new code
When a check declares `run_subset`, the system SHALL run it for the gate and pass its outcome as `subset` to `judge`. When it does not, rule 4 SHALL be skipped.

#### Scenario: Check without run_subset
- **WHEN** a check has no `run_subset`
- **THEN** `judge` receives no subset entry for it

### Requirement: Missing capability or dead VM is infra
The system SHALL end the run `ESCALATE(infra)` when the adapter lacks a required capability, and SHALL treat a `sandbox-died` run state as infra per S2.

#### Scenario: Capability missing
- **WHEN** the adapter does not declare `per-sandbox-network`
- **THEN** the run is `ESCALATE(infra)` before any VM is created

### Requirement: Gate events are logged
The system SHALL append `gate.started`, `gate.check` and `gate.ended` events (with VM name, check id, run state, duration and status, but never VM output beyond bounded excerpts) to `run.jsonl`.

#### Scenario: Events present
- **WHEN** a gate finishes
- **THEN** `run.jsonl` holds its started and ended events and one event per check

### Requirement: The gate replays the base commit's recipe
Each gate VM SHALL run the recipe read from the base commit against the candidate tree, with the prelude, the window rules, the declared-input trigger and the fingerprint probes of the recipe specifications, and SHALL record the recipe digest and the VM's image identity in the gate record.

#### Scenario: Candidate tree, base recipe
- **WHEN** a candidate changes a lockfile and leaves the script unchanged
- **THEN** the gate VM runs the base script against the candidate tree and reports the input change

#### Scenario: Digest recorded
- **WHEN** a gate finishes
- **THEN** the gate record holds the recipe digest and the image identity

#### Scenario: Same environment as the baseline
- **WHEN** a gate VM is created
- **THEN** its recipe digest equals the baseline's unless the policy or script changed at base

