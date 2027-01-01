# Verdict engine contract (from changes `s2-verdict-engine` and `s11-neutral-verdict-evidence`)

What later stories must conform to. Code: `src/harness/verdict/`, `src/harness/parsers/`.

## S1 (policy loader) must produce `CheckSpec`
`id`, `junit` (a plain file name in `$HARNESS_OUT`, a tuple of root-relative glob patterns, or None), `coverage` (file name or None), `has_run_subset`, `may_change` (tuple of globs; merge repo-wide, task `--may-change` and per-check), `tier`, `hidden`, `stability` (`Stability(min_runs=2, max_runs=3, unstable_threshold=0.20)`; hard cap of 5 runs).
`may_change` globs match the **test ID** (`classname::name`) and, when the report carries one, the test's `file`. pytest JUnit has no `file`, so use ID patterns.

## S3 (adapter) must report per check run
`exit_code` (int or None), `run_state` (`exited`, `timed-out`, `sandbox-died`), `duration`, and the raw bytes of each declared report (or None if the file is absent). Several report files (a pattern list) come as `junit_files=[(name, bytes), ...]`; a report that could not be collected (too many files, a refused file, a failed clear) comes as `junit_error=` and is infra. `CheckOutcome.report_missing` tells an absent report from an unparseable one. A killed or timed-out run needs `run_state` set; the engine does not guess.

## S5 (gate) flow
```
build_outcome(spec, exit_code=, run_state=, duration=, junit=bytes, coverage=bytes)  # per check
ev = Evidence(specs, baseline, run, subset, secrets, noop_checks)
checks = plan_reruns(ev)            # failing checks with new failures; () if infra
rerun = {id: build_outcome(...)}    # gate re-runs exactly those once, in a fresh VM
result = judge(ev, rerun)
```
- `baseline` entries are `CheckOutcome`s (same shape as run results; `to_jsonable` / `from_jsonable` for `baseline.json`). After the probe, `tests` holds the **stable set** only (ids whose status and instance counts agree in every probe run), `unstable` lists the other ids with the statuses seen per run, and `runs` is the number of probe runs. `duration` is the longest run.
- `noop_checks` are the ids whose command is only no-op words (`engine.is_noop_command`); the gate computes it.
- `subset` holds the `run_subset` outcome (base test files against new code) for checks that declare it. Absent means rule 4 is skipped.
- `secrets` are host-made descriptions (e.g. `aws-key at src/a.py:12`), never the secret value.
- The baseline is judged as infra if its own report is missing or unparseable, so do not cache such a baseline.
- Choosing the per-check timeout is S5's job (baseline durations are in `CheckOutcome.duration`).

## S6 (loop) consumes
- `result.status`: `green`, `red`, `escalate-infra`, `escalate-no-checks`, `escalate-unstable` (the loop ends it `ESCALATE(unstable-check)`).
- `result.failing_set`: compare consecutive sets for `ESCALATE(loop)`. Keys: test IDs, `check:<id>` (a check failing or broken as a whole), `disappeared:<check id>` and `skipped:<check id>` (one key per check, the finding lists the count and ids), `secret:<description>`.
- `result.feedback`: the **only** thing to put in the teaching message. Hidden-check items carry the name only (`hidden=True`, no excerpt).
- `result.findings`: severity and `retryable`. Retryable blocking findings already make the status `red`.

## S7 (report) consumes
`findings`, `evidence_quality` per check (`per-test`, `exit-only`, `none`) and `reason` for escalations. Mapping to `PASS`, `PASS-WITH-FINDINGS` and `ESCALATE(...)` is S7's job.

## Neutral rules (S11)
Statuses are `passed`, `failed`, `error`, `skipped`. There is no `xfail` or `xpass`, and no collection-error special case.
- **Counts:** every `TestResult` has `count` (instances of the id) and `failed_count`. The shown status is the worst one. A stable id is a new failure when its `failed_count` rose (a twin can no longer hide behind a failing one); a test absent from the baseline that fails is red. A lost instance (`count` fell) is a `disappeared` finding.
- **Unstable tests** (baseline only) are never judged: no new-failure, disappeared or skipped finding. One non-blocking `unstable-tests` finding per check lists them in every result. A baseline whose unstable share exceeds the check's `unstable_threshold` makes `judge` return `escalate-unstable`; `plan_reruns` returns nothing in that case.
- **Broken check:** the baseline had tests and the candidate exits non-zero with its declared report absent, or the report holds zero tests: red, key `check:<id>`, blocking retryable `check-broken` finding, never re-run. A candidate that exits 0 with no report, an unparseable report and a missing baseline report stay `escalate-infra`. The neutral fact replaces the old pytest collection-error suppression: a vanished package is one `disappeared` finding (count and a sample of ids) next to the synthetic failing test.
- **Proves nothing:** zero tests (`zero-tests`), a no-op command (`no-op-check`), never run time. Nothing left gives `escalate-no-checks`.
- Pure helpers in `verdict/stability.py`: `stable_set`, `needs_more_runs` (two agreeing runs stop the probe; otherwise continue to `max_runs`), `unstable_reason`.

## Known limits
- Replay of the five caddy reports (120 orderings: probe, gate run, one re-run) through this engine: false `disappeared` 0 (60 of 60 before), false blocks from flaky tests 10% with the default probe, against 7% in the S10 spike. The spike's script was not kept, so the gap is not explained; the remaining blocks are tests that pass in all probe runs and then fail in the gate run and the re-run (for example `TestReverseProxySNIPlaceHolder`, 2 failures in 5 runs). In the spike, running that check serially (`go test -p 1`) removed them; that is a check choice for the setup or repair agent, not a harness rule.
- The 20% unstable threshold is a guess, tuned on real repos. Two identical probe runs can hide a rare flaker; raise `stability.min_runs` for such a check.
- An exit-code-only check (no per-test report) is run once at baseline: there are no ids to compare.
- `run_subset` results are not de-flaked.
- Diff coverage is not computed; Cobertura is parsed into per-file line data only.
