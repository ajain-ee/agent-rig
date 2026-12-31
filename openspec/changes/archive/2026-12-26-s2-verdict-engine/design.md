## Context

PRD §7 step 12 says the host computes the verdict from raw files copied out of a verifier VM. That VM ran agent code, so every input file is untrusted. S2 is the first story built (S2, S1, S3, S5, S4, S6, S7), so its data shapes become the contract for S1 (policy), S3 (adapter), S5 (gate) and S6 (loop).

The v1 target is supervised (a human reads the PR), but the design must not block later unattended use. With no human, the verdict is the only gate, so cheap "vacuous pass" holes are closed now.

Python 3 with `uv` is confirmed. The first runner is pytest (JUnit and Cobertura XML).

## Goals / Non-Goals

**Goals:**
- Pure functions: same inputs give the same output, with no I/O, VM, network or model.
- Hardened parsing of hostile XML.
- Rules applied in a defined pipeline, with fixtures for every rule and for rule order.
- Output that is machine-readable and safe to hand to the loop (hidden-check redaction built in).
- Evidence-quality recorded per check.

**Non-Goals:**
- Running tests, creating VMs, or any adapter code (S3, S5).
- Policy file loading (S1). S2 only defines the `CheckSpec` type.
- Diff coverage and diff parsing (PRD §14, after the MVP loop). Coverage XML is parsed only.
- gitleaks execution. The engine takes secret findings as input.
- Jest, surefire and Go fixtures (later).
- Final verdict mapping to `PASS`, `PASS-WITH-FINDINGS`, `ESCALATE(...)` and the report (S7).

## Decisions

### D1. Pipeline, not first-match-wins
Stages: validate, de-flake, classify, collect findings; the result is the worst outcome.
- Rule 1 (missing exit code or unparseable report) short-circuits to `ESCALATE(infra)`.
- Rule 2 (flake) transforms failures before rules 3 to 6 see them.
- Rules 3 to 6 accumulate findings. A deleted test can trigger both rule 4 and rule 5.

*Alternative:* stop at the first matching rule. Rejected: it hides findings and makes `may_change` suppression ambiguous.

### D2. Flake handling is two pure functions
`plan_reruns(evidence)` returns the checks that failed. The gate (S5) re-runs exactly those once in a fresh VM. `judge(evidence, rerun_evidence)` returns the final result. A test that failed in run 1 and passed in the re-run (by test ID) is a flaky finding and counts as neither red nor "same failure".

*Alternative:* the engine returns `NeedsRerun` as an outcome. Rejected: it makes one function stateful. Two functions keep each pure.

*Granularity:* whole-check re-run, because it needs no per-language selector, so the core never decides what a test is. A cost on large suites accepted for now; only failing checks are re-run, once.

### D3. Blocking findings carry `retryable`
Disappeared or skipped tests, and a secret in the patch, are blocking and retryable. A retryable blocking finding makes the gate status **red**, so the loop (S6) resumes the writer with the finding. Each such finding adds a key to `failing_set` (`disappeared:<id>`, `skipped:<id>`, `secret:<description>`), so the existing `ESCALATE(loop)` rule (same set twice) also bounds an agent that keeps deleting the same test. Secret inputs are host-supplied descriptions, never the secret value. A non-retryable blocking finding (none exist in S2) would leave the gate green for S7 to map to `ESCALATE(blocking-finding)`.

*Alternative:* the PRD step 15 reading, where any blocking finding escalates at once. Rejected: gives the agent no chance to fix a fixable mistake.

### D4. Shared shapes
- `CheckSpec`: `id`, report paths and formats, whether `run_subset` is declared, `may_change` globs, tier. S1's loader produces it.
- `CheckOutcome`: `check_id`, `exit_code`, `run_state` (exited, timed-out, sandbox-died), `duration`, per-test statuses by ID, optional coverage. The baseline (`baseline.json`) stores the same shape, so comparison is outcome against outcome.
- `GateResult`: status (green, red, escalate-infra), findings, `failing_set`, `evidence_quality` per check, `feedback`.
- `Finding`: kind, severity (blocking or non-blocking), `retryable`, subject IDs, message.

### D5. Test status mapping is explicit and table-driven
JUnit maps to passed, failed, error, skipped, xfail and xpass. pytest xfail appears as skipped with a marker and strict xpass as a failure. Both are covered by fixtures taken from real pytest runs, not hand-written XML.

### D6. Hardened, bounded parsing
Use `defusedxml` (or equivalent) with a file-size cap. No entity expansion, no external references. Hostile or odd content is handled by rule:
- Duplicate IDs in one report: a failure wins.
- A `tests=` count that disagrees with the testcases: the actual testcases win.
- Any exception from a parser is treated as an unparseable report (rule 1).

### D7. Timeout is a failing check, not `infra`
The adapter reports `run_state`. A timed-out check is red, as the agent may have introduced a hang. It is `infra` only if the baseline also timed out for the same check or the sandbox died. Baseline durations (stored in `baseline.json`) support picking a timeout, but choosing the value belongs to S5.

### D8. Vacuous-pass and baseline-failing findings
- A check that ran zero tests: non-blocking finding. With a nonzero baseline count, rule 5 already marks them disappeared.
- A check that was red at baseline with only an exit code gives no signal, so the comparison is "not evaluable" and the finding says so.
- If no check gives any signal (all zero-test or none-evaluable): `ESCALATE(no-checks)`, so a run never reports green on nothing.
- Baseline-failing tests that still fail: non-blocking finding with their IDs.

### D9. Hidden checks and the feedback view
Each failure carries `source` (declared or hidden). `GateResult.feedback` is built by the engine: hidden failures contain only the scenario name, never excerpts. Declared failures may carry a short excerpt. The loop reads `feedback`, never raw evidence, so a leak requires bypassing the engine.

### D10. `failing_set` is canonical
A sorted, deduplicated set of keys: test IDs, `check:<id>` for a check failing as a whole (exit code only, timeout, or a non-zero exit with every test passing, such as a coverage threshold), and the retryable-finding keys from D3. Flaky tests are excluded. S6 compares consecutive sets for `ESCALATE(loop)`.

### D11. `may_change` matching
Matched against test-ID patterns and, when the JUnit record carries a file path, against path globs. JUnit file attributes vary by runner, so ID patterns are the dependable form and the docs say so.

### D12. Package layout
`src/harness/verdict/` (rules, types), `src/harness/parsers/` (junit, coverage), `tests/fixtures/<scenario>/`. S2 adds only what it needs to `pyproject.toml`; S1 adds the CLI and policy loader on top.

### D13. Collection errors
pytest reports a collection error as a new erroring testcase with an empty classname. The engine treats "a new ERROR test whose ID has no `::`" as a collection error and suppresses disappeared-test findings for that check. This is pytest-specific and isolated in one helper (`_has_collection_error`); other runners need their own detection.

### D14. Rule 4 results are not de-flaked
Only the main checks are re-run (D2). A flaky old test in a `run_subset` run counts as red and the loop retries. Accepted for v1.

### D15. Non-zero exit with all tests passing
A per-test check that exits non-zero while no test failed (coverage threshold, crash after the report was written) is a failing check (`check:<id>`), unless the baseline did the same.

## Risks / Trade-offs

- **Weak tests still look green** → Out of scope for S2. Evidence quality is recorded so later hardening (mutation, hidden checks) can build on it.
- **Test ID instability** (parametrised names, renames) can cause false "disappeared" findings → `may_change` suppresses them; findings are retryable; the report names the IDs.
- **Collection errors** cause many tests to vanish and flood rule 5 → when a check is red from a collection error, "disappeared" findings for that check are suppressed as noise.
- **Whole-check re-run is slow on big suites** → only failing checks, once. Per-test selectors can be added later.
- **Parser divergence** between real runners → fixtures come from real pytest runs; jest and others come later with their own fixtures.
- **Adapter contract drift** (S3 must report `run_state`) → recorded in the proposal impact; S3 must follow the types here.

## Open Questions

- Should a "check ran zero tests with zero baseline" finding be blocking for unattended task classes? It is non-blocking in v1.
- Is `ESCALATE(no-checks)` the right reason for "no signal from any check", or should it be a distinct reason? PRD §7 lists only the existing reasons.
