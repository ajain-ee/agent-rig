## 1. Project setup

- [x] 1.1 Create minimal `uv` Python package (`src/harness/`, `pyproject.toml`, pytest config) with no CLI
- [x] 1.2 Add `defusedxml` and pytest as dependencies; confirm `uv run pytest` runs an empty suite
- [x] 1.3 Create `tests/fixtures/` layout (one directory per scenario)

## 2. Shared types (design D4)

- [x] 2.1 Define `CheckSpec`, `CheckOutcome`, `Finding`, `GateResult` as typed immutable data
- [x] 2.2 Define `run_state` (exited, timed-out, sandbox-died) and evidence quality values
- [x] 2.3 Add JSON serialise and round-trip tests for all result types

## 3. Parsers (report-parsing spec)

- [x] 3.1 Generate real pytest JUnit and Cobertura fixtures (passed, failed, error, skipped, xfail, strict xpass, collection error)
- [x] 3.2 Implement JUnit parser with the status mapping table (D5)
- [x] 3.3 Implement Cobertura parser
- [x] 3.4 Harden parsing: no entity expansion, size cap, unparseable result instead of exceptions (D6)
- [x] 3.5 Handle duplicate IDs and count mismatch; add hostile-XML fixtures (entity bomb, oversized, truncated)

## 4. Verdict rules (verdict-rules spec)

- [x] 4.1 Implement validate stage and rule 1 short-circuit, including timeout handling (D7)
- [x] 4.2 Implement `plan_reruns` and the flaky pass inside `judge` (D2)
- [x] 4.3 Implement new-failure classification against baseline
- [x] 4.4 Implement old-tests-against-new-code (rule 4) with `run_subset` gating and `may_change` matching (D11)
- [x] 4.5 Implement disappeared and skipped test findings, with collection-error suppression (D3)
- [x] 4.6 Implement secret findings from host-supplied input
- [x] 4.7 Implement exit-code-only degradation and "not evaluable" handling
- [x] 4.8 Implement zero-test finding, baseline-still-failing finding, and `ESCALATE(no-checks)` (D8)

## 5. Output (verdict-output spec)

- [x] 5.1 Build canonical `failing_set` (D10)
- [x] 5.2 Record evidence quality per check
- [x] 5.3 Build redacted feedback view for hidden checks (D9)
- [x] 5.4 Verify the engine performs no I/O and is deterministic (repeat-evaluation test)

## 6. Fixture tests

- [x] 6.1 One test scenario per rule (real pytest XML for the end-to-end cases; builders for the rest) (new-failure, flaky, disappeared, may-change-covers, exit-only, zero-tests, timeout, baseline-still-red)
- [x] 6.2 Rule-order matrix: infra beats new failure, flaky beats new failure, rule 4 plus 5 accumulate
- [x] 6.3 Hidden-redaction fixture: hidden failure with assertion text never appears in feedback
- [x] 6.4 Run full suite and fix failures

## 7. Handoff notes

- [x] 7.1 Document the types S1 (policy loader), S3 (adapter `run_state`) and S5 (gate `plan_reruns` then `judge`, `run_subset`) must conform to
- [x] 7.2 Update `docs/stories.md` order line to S2, S1, S3, S5, S4, S6, S7
