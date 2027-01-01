## Why

The verdict engine judges test results with rules shaped by pytest. The S10 spike (`docs/s10-spike-findings.md`) ran Go, Maven, Gradle and Rust and showed four ways those rules give wrong answers on other stacks: test ids that change between runs (Go `t.TempDir()` subtests), ids that repeat (okhttp: 3,826 testcases, 3,010 ids), a compile break that looks different per tool (or leaves stale reports behind), and flaky tests that one baseline run cannot identify (false blocks 27% of the time on caddy, 7% with a 3-run probe). The language-agnostic track (S11 to S18) cannot start until the referee is neutral.

## What Changes

- Add a **baseline stability probe**: run each check's baseline more than once (adaptive, configurable), keep the *stable set* of test ids and statuses, and judge the candidate only against that set. Unstable tests are reported, not judged.
- Add an **unstable check** outcome: when too many of a check's tests flip (default 20%, configurable), the run escalates instead of guessing.
- Keep an **occurrence count** per test id so duplicate ids cannot mask each other and a lost instance is noticed.
- Replace pytest-specific rules with **neutral facts**: a check that had tests at baseline and now has none, or exits non-zero with no fresh report, is *broken* (red, retryable), not infra. Remove the pytest collection-error special case and the `xfail` / `xpass` statuses.
- **Clear report locations before every check run** so a stale report from an earlier run cannot be read as evidence.
- Let `reports.junit` name **several report files** (glob patterns under the project root) and merge them, because Maven and Gradle write one XML per test class.
- Make "checks that prove nothing" guards **tool-blind**: count-based, never run-time-based.
- Add per-check policy keys for probe size and the unstable threshold.
- **BREAKING:** the pytest-only rules (`_has_collection_error`, `xfail` status, strict-`xpass` failure) are removed. Baseline cache entries written before this change are ignored (new cache key part).

## Capabilities

### New Capabilities
- `baseline-stability`: adaptive multi-run baseline, stable set, unstable tests and unstable checks, and the per-check knobs.
- `check-integrity`: neutral detection of a broken check, report hygiene (clear before run, merge several files) and tool-blind "proves nothing" guards.

### Modified Capabilities
- `report-parsing`: drop `xfail` / `xpass`; keep per-id occurrence counts; parse and merge several files.
- `verdict-rules`: judge against the stable set; broken check is red, not infra; disappeared and skipped rules use counts; remove collection-error suppression; count-based vacuous-pass rule.
- `policy-loading`: `reports.junit` accepts a list of patterns; new per-check `stability` key.
- `baseline-cache`: the baseline runs the probe; the cache key includes the stability settings.
- `gate-run`: clear report locations before each check; collect several report files.
- `verdict-output`: add the `escalate-unstable` status and the new finding kinds.

## Impact

- Code: `src/harness/verdict/` (engine, types, outcome), `src/harness/parsers/junit.py`, `src/harness/policy.py`, `src/harness/gate/` (baseline, checks), `src/harness/final_verdict.py` and `report.py` (new status and findings), `doctor.py` (new policy keys).
- Tests: the verdict and parser tests are rewritten from scratch (no pytest-compatibility constraint, by decision). Fixtures are trimmed from the S10 captures (Go gotestsum, Maven surefire, Gradle, Rust nextest).
- Docs: `docs/verdict-engine-contract.md`, `docs/gate-contract.md`, `docs/policy-and-run-store-contract.md`.
- Cost: no model tokens. Baseline time grows by the probe (2 to 3 times), paid once per base commit because the result is cached.
- Out of scope: fixing flakiness itself (for example `go test -p 1`), which is a recipe choice (S12, S17), and discovering checks (S16).
