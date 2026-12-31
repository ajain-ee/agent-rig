## ADDED Requirements

### Requirement: Run order and cleanup
`harness run` SHALL, after the policy loads with at least one check, run the baseline (S5), start the model injector, create and prepare the writer VM, run the loop, destroy the writer VM, and only then stop the injector. Every VM it creates SHALL be destroyed on success, on every escalation and on interrupt.

#### Scenario: VM destroyed before the injector stops
- **WHEN** a run ends for any reason
- **THEN** `sandbox.destroyed` for the writer VM is logged before `injector.stopped`

#### Scenario: Interrupt
- **WHEN** the run is interrupted with Ctrl-C
- **THEN** the writer and any verifier VM are destroyed and the run still writes `run.ended` and `report.md`

#### Scenario: Baseline failure
- **WHEN** the baseline raises an infrastructure failure
- **THEN** no writer VM is created and the run ends `ESCALATE(infra)`

### Requirement: One iteration
Each iteration SHALL be: run the session (first, or resumed), classify it, extract the patch, run the host pre-check, run the gate with the patch, then decide. Iteration numbers SHALL be 1-based and shared with the gate's `patch-<n>.diff`.

#### Scenario: Green first time
- **WHEN** the first session's patch passes the gate with status `green`
- **THEN** the run ends with outcome `gated` after one iteration and the stored patch for that iteration is the last verified patch

#### Scenario: Red then green
- **WHEN** the first gate is red and the second is green
- **THEN** the writer is resumed once and the run ends `gated`

### Requirement: Teaching message
On a red gate the system SHALL resume the writer with a message made only from host-computed facts: the gate's `feedback`, the paths the gate restored to their base content (path names only), and the retry count remaining. The message SHALL be capped at 4,000 characters with a visible truncation note. Hidden-check items SHALL appear by name only, as the gate supplies them. Nothing taken from the writer VM's output SHALL be placed in it.

#### Scenario: Restored paths are named
- **WHEN** the gate restored `conftest.py` and the checks failed
- **THEN** the message says `conftest.py` was reverted to its base content and is protected

#### Scenario: Capped message
- **WHEN** the feedback exceeds the cap
- **THEN** the message is truncated with a note

#### Scenario: Hidden check
- **WHEN** the failing set includes a hidden item
- **THEN** the message names it without any excerpt

### Requirement: Same failing set escalates as a loop
If the gate is red and its failing set equals the failing set of the immediately preceding red gate (as sets, so order does not matter), the run SHALL end `ESCALATE(loop)` without resuming the writer. Retry limits bound alternating sets.

#### Scenario: Same set twice
- **WHEN** two consecutive gates are red with the same failing set
- **THEN** the run ends `ESCALATE(loop)`

#### Scenario: Different set
- **WHEN** the second red gate has a different failing set
- **THEN** the writer is resumed

#### Scenario: Install failure repeats
- **WHEN** the failing set is `install:failed` twice in a row
- **THEN** the run ends `ESCALATE(loop)`

### Requirement: An empty effective patch is not a pass
If the host pre-check finds no change (an empty patch, or a patch whose every path was restored from base), the system SHALL NOT run the gate. It SHALL treat the iteration as red with the failing key `no-change` and resume the writer with a message saying no change was detected. If the previous red iteration was also `no-change`, the run SHALL end `ESCALATE(no-change)`.

#### Scenario: Agent changed nothing
- **WHEN** the session ends `ok` and the extracted patch is empty
- **THEN** no verifier VM is created and the writer is resumed once

#### Scenario: Only protected paths changed
- **WHEN** the patch touches only protected paths that the pre-check would restore
- **THEN** it is treated as no change

#### Scenario: Still nothing
- **WHEN** the writer is resumed after `no-change` and again changes nothing
- **THEN** the run ends `ESCALATE(no-change)`

### Requirement: Patch rejection by kind
When intake rejects a patch, the system SHALL act on the rejection's kind: `agent` (symlink, submodule, executable bit, unsafe path) is red with the failing key `patch:<detail>` and the rejection's reason in the teaching message; `size` ends `ESCALATE(limit)`; `apply` and any unknown kind end `ESCALATE(infra)`. An `agent` rejection repeated with the same key ends `ESCALATE(loop)`.

#### Scenario: Executable bit
- **WHEN** the patch sets an executable bit with no opt-in
- **THEN** no gate VM is created, the writer is resumed with the reason, and the next patch is gated normally

#### Scenario: Patch too large
- **WHEN** the patch exceeds the intake size cap
- **THEN** the run ends `ESCALATE(limit)`

#### Scenario: Patch does not apply
- **WHEN** the patch does not apply to the base commit
- **THEN** the run ends `ESCALATE(infra)`, because extraction is broken, not the agent

### Requirement: Limits
The system SHALL end the run `ESCALATE(limit)` when any of these is reached: the number of gates exceeds `retries + 1` (the `standard` path's `retries` from the policy, else 3), the total turns reach the turn limit, the run's wall-clock time since the writer started reaches the time limit (gate time included), or the pre-check's diff size exceeds the diff limit. The diff limit SHALL be checked before any verifier VM is created. A limit decision SHALL name which limit and its value.

#### Scenario: Retries exhausted
- **WHEN** the gate is red with a new failing set and no retries remain
- **THEN** the run ends `ESCALATE(limit)` naming the retry limit

#### Scenario: Diff too large
- **WHEN** the pre-check's diff size is over the limit
- **THEN** no verifier VM is created and the run ends `ESCALATE(limit)`

#### Scenario: Turns exhausted
- **WHEN** a session ends with `error_max_turns`
- **THEN** the run ends `ESCALATE(limit)` naming the turn limit

#### Scenario: Wall clock includes gates
- **WHEN** gate time uses up the remaining wall-clock time
- **THEN** the loop does not start another session and ends `ESCALATE(limit)`

### Requirement: Hard stops and infrastructure failures
A session class other than `ok`, `InjectorUnreachable`, a dead writer VM, a failed extraction, `GateInfra`, `BaselineInfra` and `CapabilityError` SHALL end the run without a gate. `turns` and `timeout` with model traffic map to `ESCALATE(limit)`; the rest map to `ESCALATE(infra)`. The report SHALL carry the reason text.

#### Scenario: Injector dead at start
- **WHEN** the start-up probe fails
- **THEN** no session starts and the run ends `ESCALATE(infra)`

#### Scenario: Session error
- **WHEN** a session returns `is_error` with an authentication or API error
- **THEN** the run ends `ESCALATE(infra)` and the gate is not run

#### Scenario: Writer VM dies
- **WHEN** the VM stops during a session
- **THEN** the run ends `ESCALATE(infra)`

### Requirement: Loop record
The system SHALL log `writer.started`, `writer.session` (see `writer-session`), `writer.patch` (iteration, bytes, changed paths count, diff size), `loop.decision` (iteration, decision and reason) and `loop.ended` to `run.jsonl`, and SHALL record the iteration number of the last verified patch so S7 can build the branch from `patch-<n>.diff`.

#### Scenario: Decisions are readable
- **WHEN** a run goes red, red with a different set, then green
- **THEN** `run.jsonl` has three `loop.decision` events with those outcomes

#### Scenario: Last verified patch
- **WHEN** a run ends `gated` on iteration 2
- **THEN** `loop.ended` names iteration 2 and `patch-2.diff` exists

### Requirement: Gate record
The system SHALL write `gate-<n>.json` for every gate that ran, holding the engine's result (status, failing set, findings, evidence quality, feedback), the paths the gate restored, intake findings, the changed lockfile if any, the checks re-run and the notes, and SHALL hand the last green gate's record to the caller with the `gated` outcome, so the final verdict can be computed from findings without re-running anything.

#### Scenario: Findings survive
- **WHEN** the last gate is green with a `flaky` finding
- **THEN** `gate-<n>.json` lists the finding and the outcome carries the same record

#### Scenario: Red gates are recorded too
- **WHEN** a gate is red
- **THEN** its `gate-<n>.json` exists with the failing set
