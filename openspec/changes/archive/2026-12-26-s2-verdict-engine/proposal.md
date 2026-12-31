## Why

The harness must decide "is this agent's change good?" on the host, from raw files, never from a process that ran agent code. Everything later (baseline, gate, writer loop, report) reads and writes the data shapes this engine defines, and it is pure code, so it can be built and tested first with fixtures and no VM or model.

## What Changes

- Add a pure Python verdict engine (no sandbox, no network, no model) that takes host-observed evidence about checks and returns a gate result, findings, a failing set and a feedback view.
- Add hardened parsers for JUnit XML and Cobertura coverage XML. Inputs are untrusted bytes from a VM that ran agent code.
- Implement the PRD §7 rules as a pipeline: validate, de-flake, classify against baseline, collect findings. Rule 1 short-circuits; the rest accumulate and the worst outcome wins.
- Split flake handling into two pure functions, `plan_reruns` and `judge`, so the gate (S5) can run the re-run in a VM between them. Flake re-run granularity is the whole failing check, compared by test ID.
- Blocking findings carry a `retryable` flag. Disappeared tests and secrets are retryable, so the loop (S6) can tell the agent what to fix instead of escalating at once.
- Close the cheap "vacuous pass" holes: a check that ran zero tests, a timeout (a failing check, not `infra`, unless the baseline also timed out or the sandbox died), and baseline-failing tests that still fail (non-blocking finding).
- Record evidence quality per check (per-test, exit-code-only, none) so a later "safe unattended?" policy can read it.
- Define the shared shapes: `CheckSpec`, `CheckOutcome` (same shape for baseline and run), `GateResult`, `Finding`.
- Create the minimal Python package and test setup with `uv` (CLI, policy loader and run store are S1).
- Start with pytest JUnit fixtures generated from real runs; jest is out of scope for this change.

## Capabilities

### New Capabilities
- `report-parsing`: Safe parsing of JUnit XML and Cobertura coverage XML from untrusted files into per-test and per-check outcomes.
- `verdict-rules`: The ordered gate rules (infra, flake, new failure, old tests against new code, disappeared or skipped tests, secrets), degradation for exit-code-only checks, and the vacuous-pass, timeout and baseline-failing rules.
- `verdict-output`: The structured result: gate status, findings with severity and retryable flag, canonical failing set, evidence quality, and the redacted feedback view for hidden checks.

### Modified Capabilities
<!-- None. No existing specs. -->

## Impact

- New Python package (engine, parsers, types) and a `tests/` tree with fixture directories; managed with `uv`.
- S1 (policy loader) must produce the `CheckSpec` type defined here.
- S3 (adapter) must report per-check outcome as exited, timed-out or sandbox-died, plus the exit code.
- S5 (gate) orchestrates `plan_reruns` then `judge`, and runs `run_subset` for rule 4.
- S6 (loop) consumes `failing_set`, `retryable` and the feedback view.
- Diff coverage and the diff parser are out of scope (PRD §14: after MVP loop). Only the coverage XML is parsed.
- No new runtime services or network use.
