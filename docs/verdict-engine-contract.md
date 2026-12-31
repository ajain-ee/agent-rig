# Verdict engine contract (from change `s2-verdict-engine`)

What later stories must conform to. Code: `src/harness/verdict/`, `src/harness/parsers/`.

## S1 (policy loader) must produce `CheckSpec`
`id`, `junit` (report file name or None), `coverage` (file name or None), `has_run_subset`, `may_change` (tuple of globs; merge repo-wide, task `--may-change` and per-check), `tier`, `hidden`.
`may_change` globs match the **test ID** (`classname::name`) and, when the report carries one, the test's `file`. pytest JUnit has no `file`, so use ID patterns.

## S3 (adapter) must report per check run
`exit_code` (int or None), `run_state` (`exited`, `timed-out`, `sandbox-died`), `duration`, and the raw bytes of each declared report (or None if the file is absent). A killed or timed-out run needs `run_state` set; the engine does not guess.

## S5 (gate) flow
```
build_outcome(spec, exit_code=, run_state=, duration=, junit=bytes, coverage=bytes)  # per check
ev = Evidence(specs, baseline, run, subset, secrets)
checks = plan_reruns(ev)            # failing checks with new failures; () if infra
rerun = {id: build_outcome(...)}    # gate re-runs exactly those once, in a fresh VM
result = judge(ev, rerun)
```
- `baseline` entries are `CheckOutcome`s (same shape as run results; `to_jsonable` / `from_jsonable` for `baseline.json`).
- `subset` holds the `run_subset` outcome (base test files against new code) for checks that declare it. Absent means rule 4 is skipped.
- `secrets` are host-made descriptions (e.g. `aws-key at src/a.py:12`), never the secret value.
- The baseline is judged as infra if its own report is missing or unparseable, so do not cache such a baseline.
- Choosing the per-check timeout is S5's job (baseline durations are in `CheckOutcome.duration`).

## S6 (loop) consumes
- `result.status`: `green`, `red`, `escalate-infra`, `escalate-no-checks`.
- `result.failing_set`: compare consecutive sets for `ESCALATE(loop)`. Keys: test IDs, `check:<id>`, `disappeared:<id>`, `skipped:<id>`, `secret:<description>`.
- `result.feedback`: the **only** thing to put in the teaching message. Hidden-check items carry the name only (`hidden=True`, no excerpt).
- `result.findings`: severity and `retryable`. Retryable blocking findings already make the status `red`.

## S7 (report) consumes
`findings`, `evidence_quality` per check (`per-test`, `exit-only`, `none`) and `reason` for escalations. Mapping to `PASS`, `PASS-WITH-FINDINGS` and `ESCALATE(...)` is S7's job.

## Known limits
- Collection-error detection is pytest-specific (`_has_collection_error`).
- `run_subset` results are not de-flaked.
- JUnit status `xpass` is never produced from pytest output (a non-strict xpass looks like a pass).
- Diff coverage is not computed; Cobertura is parsed into per-file line data only.
