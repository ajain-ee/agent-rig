## Context

`verdict/engine.py` compares a candidate run to one baseline run, per check, by test id. Measured on four stacks (S10 spike, plus the two follow-up spikes on caddy):

| Assumption in the engine | What happened |
|---|---|
| An id is the same in every run | Go subtest names built from `t.TempDir()` change every run, so the baseline id is "disappeared" on every gate run (60 of 60 simulated gates) |
| An id is unique | okhttp: 3,826 testcases, 3,010 ids; worst status wins, so one twin can hide another |
| A collection error is an ERROR testcase with an empty classname | Go reports `FAILED TestMain`, body `[build failed]`; Maven leaves 343 stale reports; Rust writes none |
| One baseline run is the truth | Go false "new failure" blocks on identical code: 27% with one run, 13% with two, 7% with three. The cause was cross-package parallelism (`-p 1` gave 14 failures on all six runs) |
| A missing report means infra | For a candidate run it usually means the agent broke the build |

The engine is pure code over `CheckOutcome` values, so the design is mostly data shape and rule order. Decisions taken with the user: no regression constraint from the pytest tests (clean slate), everything neutral, threshold configurable, probe adaptive and free of model cost (it runs in VMs).

## Goals / Non-Goals

**Goals:**
- Verdict rules whose meaning does not depend on the test runner.
- A baseline that tells reliable tests from unreliable ones before anyone is blamed.
- No silent loss of a proven test, including duplicate ids.
- A broken build by the agent is red and retryable, not an infra escalation.

**Non-Goals:**
- Curing flakiness. The report names the flipping tests; serialising or repairing is S12 / S17.
- Choosing or discovering checks (S16), recipes (S12), network learning (S13).
- Changing sandbox, injector, loop or branch code beyond the new status and finding kinds.

## Decisions

**D1. Stable set, defined on the baseline only.** For a check, run the baseline `k` times. A test id is *stable* when it appears in every run with the same status. Everything else in the union is *unstable*. The gate judges stable ids only. An id that is not in the baseline at all (a new test) is judged as today (a failing new test is red). *Alternative:* judge everything and lean on the one-rerun flake rule. Rejected: the spike showed a 7 to 27% false-block rate even with it.

**D2. Adaptive probe.** Run 2 baselines. If ids and statuses agree, stop. If they differ, run another, up to `max_runs` (default 3, hard cap 5). A check whose runs disagree gets the extra runs; a steady check pays for two. *Alternative:* always 3. Rejected as needless cost for steady checks. Two identical runs can still hide a rare flaker (13% residual in the spike), so the default for a check that asked for it is configurable: `stability.min_runs` (2 to `max_runs`).

**D3. Unstable check.** `unstable_fraction = unstable ids / union of ids`. When it exceeds `unstable_threshold` (default 0.20, configurable per check, range 0 to 1) the baseline is not used and the run ends `ESCALATE(unstable-check)` naming the check and listing the top flipping tests. The 20% value is a guess, recorded as such, and tuned on real repos. *Alternative:* fail open with a finding. Rejected: the verdict would claim evidence it does not have.

**D4. Occurrence counts.** The parser returns, per id, `count` (instances) and `failed_count`. Worst-status-wins stays for the id's display status. The engine then compares counts: a stable id is a *new failure* when `failed_count` rose, and *disappeared* when `count` fell. This closes the masking gap at no cost to unique-id repos.

**D5. Neutral "broken check" fact.** After a candidate run:
- declared report absent AND exit non-zero AND the baseline check had at least one test → `check-broken` (blocking, retryable, key `check:<id>`);
- report present AND zero tests AND baseline had tests → `check-broken`;
- declared report absent AND exit 0 → infra (the check lied or is misconfigured);
- baseline report absent → infra (unchanged: nothing to compare to).
The per-test `disappeared` finding stays for partial loss. The pytest suppression ("collection error hides disappeared") is deleted; the feedback groups one `disappeared` finding per check, so a Go package that vanished is one finding with a count and a sample, next to the synthetic `TestMain` failure.

**D6. Report hygiene.** Before every check run (baseline probe runs, gate, rerun) the host removes everything the check's `reports` patterns match, inside the VM, then runs the check. So a present report is always fresh. Reports are expanded only under the project root, no symlink following, with a file-count cap (1,000) and the existing per-file and merged size caps (merged Maven report was 18.8 MB; the parser cap is 50 MB).

**D7. Several report files.** `reports.junit` stays a plain file name in `$HARNESS_OUT` (today's form) or becomes a list of glob patterns relative to the project root. Files are copied out one at a time (existing rule), parsed separately, then merged by concatenating testcases. The same id in two files counts as two instances (D4).

**D8. Tool-blind guards.** A check *proves nothing* when: its report has zero testcases; its command is only no-op words (`true`, `:`, `echo`, `exit 0`); or it declares a report and exits 0 with none. Never run time (whole ripgrep suite: 1.3 s). These produce the existing non-blocking `zero-tests` finding, a new `no-op-check` finding, and `ESCALATE(no-checks)` when nothing is left.

**D9. Statuses.** TestStatus becomes `passed`, `failed`, `error`, `skipped`. `xfail`, `xpass` are removed; a skipped-marker with an xfail type is just skipped. Rule "became skipped" still covers a test that stopped running.

**D10. Cache key.** The baseline cache key adds the stability settings (`min_runs`, `max_runs`, threshold) and a format version, so old single-run entries are not reused. The cache stores the stable set, the unstable list and per-id counts, not only one run.

## Risks / Trade-offs

- [Probe triples baseline time on flaky checks; commons-lang would take about 5 extra minutes once] → adaptive stop at 2 for steady checks, cached per base commit, `max_runs` configurable.
- [Two identical runs can hide a rare flaker (13% false blocks in the spike)] → existing one-rerun rule still runs; `min_runs` can be raised; findings list flippers for repair (S17).
- [20% threshold is a guess] → configurable, recorded in reports, revisited after the first real repos.
- [A repo whose unstable tests are exactly the ones the agent breaks] → unstable tests are excluded from judgement but listed as a non-blocking finding every time, so it stays visible.
- [Cleaning report globs could delete something the repo needs] → patterns are limited to the project root and must match files only; a pattern that matches a protected path or a tracked source file fails policy loading.
- [Breaking the engine's pytest-specific behaviour] → accepted by decision; tests are rewritten and the old messages are not preserved.
- [Go's unstable ids (`TestX//tmp/...`) stay unstable forever] → correct: they are reported as unstable and never judged.

## Migration Plan

1. Land parser, types and engine changes with rewritten tests and trimmed fixtures (Go, Maven, Gradle, Rust, pytest).
2. Land policy keys and report hygiene in the gate.
3. Land the probe in the baseline and the new cache key; old cache entries are ignored and rebuilt.
4. Update the three contract documents and `doctor`.
Rollback: revert the change; the cache is keyed by version so stale entries are harmless.

## Open Questions

- Should `min_runs` default to 2 everywhere, or to 3 for a check whose first two runs already disagreed in the last recorded baseline? (Start with 2 and observe.)
- Rust flakiness (6 flips in two runs) has no measured cause. Assume parallelism like Go; confirm with the first real Rust fixture.
