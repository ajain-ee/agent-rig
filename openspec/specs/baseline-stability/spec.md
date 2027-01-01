# baseline-stability Specification

## Purpose
TBD - created by archiving change s11-neutral-verdict-evidence. Update Purpose after archive.
## Requirements
### Requirement: Adaptive baseline probe
The system SHALL run each check's baseline at least twice and stop when two consecutive runs agree on every test id and status. When they disagree it SHALL run further baselines until the stable set stops changing or the check's `max_runs` is reached. Each probe run SHALL use a fresh VM prepared the same way.

#### Scenario: Steady check stops at two runs
- **WHEN** the second baseline run has the same ids and statuses as the first
- **THEN** no third run is made and the stable set is that common set

#### Scenario: Disagreement triggers more runs
- **WHEN** the second run differs from the first and `max_runs` is 3
- **THEN** a third baseline run is made

#### Scenario: Cap respected
- **WHEN** runs keep disagreeing and `max_runs` is reached
- **THEN** no further run is made and the unstable tests are recorded

#### Scenario: Probe costs no model tokens
- **WHEN** the probe runs
- **THEN** no model session is started

### Requirement: Stable set
The system SHALL define, per check, a test as stable when its id is present in every probe run with the same status, and unstable otherwise. The baseline it stores SHALL list the stable set, the unstable ids with the statuses seen, and the occurrence count per id.

#### Scenario: Volatile id is unstable
- **WHEN** a test id appears in one baseline run and not in the others
- **THEN** it is recorded as unstable

#### Scenario: Flipping status is unstable
- **WHEN** a test passes in one run and fails in another
- **THEN** it is recorded as unstable

#### Scenario: Consistent failure is stable
- **WHEN** a test fails in every run
- **THEN** it is stable and recorded as failing at baseline

### Requirement: Unstable check escalates
The system SHALL end a run with `ESCALATE(unstable-check)` when the share of unstable ids in a check's baseline (unstable ids divided by all ids seen) exceeds the check's `unstable_threshold`. The escalation reason SHALL name the check and list the most frequently flipping tests.

#### Scenario: Above threshold
- **WHEN** 60 of 100 ids are unstable and the threshold is 0.20
- **THEN** the result is `ESCALATE(unstable-check)` naming the check

#### Scenario: Below threshold
- **WHEN** 10 of 100 ids are unstable and the threshold is 0.20
- **THEN** the run continues and the 10 ids are reported as a non-blocking finding

#### Scenario: Threshold override
- **WHEN** a check sets `unstable_threshold: 0.5`
- **THEN** 40 unstable of 100 ids does not escalate

### Requirement: Configurable probe settings
The system SHALL read `min_runs` (default 2), `max_runs` (default 3) and `unstable_threshold` (default 0.20) per check, SHALL enforce a hard cap of 5 on `max_runs`, and SHALL reject a policy where `min_runs` exceeds `max_runs`.

#### Scenario: Defaults
- **WHEN** a check sets no stability keys
- **THEN** the probe uses 2, 3 and 0.20

#### Scenario: Cap
- **WHEN** a check sets `max_runs: 9`
- **THEN** policy loading fails naming the key and the cap of 5

### Requirement: Unstable tests are not judged but stay visible
The system SHALL exclude unstable ids from new-failure, disappeared and skipped judgement in the gate and SHALL record one non-blocking finding per check listing them, in every gate result.

#### Scenario: Unstable test fails in the gate
- **WHEN** a baseline-unstable test fails in the candidate run
- **THEN** the gate is not red for it and the finding lists it

#### Scenario: Reported every time
- **WHEN** a check has unstable baseline tests
- **THEN** every gate result and final report for that check lists them

