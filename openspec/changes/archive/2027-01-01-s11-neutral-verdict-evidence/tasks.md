## 1. Types and parser

- [x] 1.1 Remove `xfail` and `xpass` from `TestStatus`; add `count` and `failed_count` to `TestResult`; add `GateStatus.ESCALATE_UNSTABLE` and finding kinds `CHECK_BROKEN`, `UNSTABLE_TESTS`, `NO_OP_CHECK`
- [x] 1.2 Rewrite `parsers/junit.py`: no runner-specific statuses, per-id counts, worst status for display
- [x] 1.3 Add a multi-file merge helper (per-file parse, merged result, any unparseable file makes the report unparseable)
- [x] 1.4 Trim fixtures from the S10 captures (Go gotestsum, Maven surefire, Gradle, Rust nextest, pytest) into `tests/fixtures/`, each under 200 KB, and record where each came from
- [x] 1.5 Parser tests: each stack parses, duplicate ids keep counts, several files merge, hostile input still rejected

## 2. Policy

- [x] 2.1 Accept `reports.junit` as a file name or a list of root-relative glob patterns; reject absolute paths, `..`, and patterns that match protected paths
- [x] 2.2 Add the per-check `stability` key (`min_runs`, `max_runs`, `unstable_threshold`) with defaults 2, 3, 0.20, hard cap 5, and validation
- [x] 2.3 Carry `stability` on `CheckSpec`; include it in the policy hash
- [x] 2.4 Policy tests for every scenario in the policy-loading spec

## 3. Stable set and probe logic (pure code)

- [x] 3.1 Implement `stable_set(runs)` returning stable ids with counts, unstable ids with the statuses seen, and the unstable share
- [x] 3.2 Implement the adaptive stop rule (2 agreeing runs stop; otherwise continue to `max_runs`)
- [x] 3.3 Implement the unstable-check decision with the top flipping tests for the reason text
- [x] 3.4 Tests using the caddy fixtures: the random `TempDir` id is unstable, a steady check stops at 2, a flaky check reaches 3, 60% unstable escalates, 10% does not

## 4. Verdict engine

- [x] 4.1 Restrict judgement to the stable set; add one non-blocking `unstable-tests` finding per check
- [x] 4.2 New-failure rule by failed-instance count; a test absent from the baseline that fails is red
- [x] 4.3 Disappeared and skipped rules by occurrence count; one finding per check with count and sample; delete `_has_collection_error` and the suppression
- [x] 4.4 Broken-check rule (missing report with non-zero exit, or zero tests, when the baseline had tests); candidate exit 0 with no report stays infra
- [x] 4.5 Tool-blind proves-nothing guards (zero tests, no-op command words); remove any duration-based logic
- [x] 4.6 Rewrite the verdict tests from scratch against the new fixtures; cover every scenario in verdict-rules, verdict-output and check-integrity

## 5. Gate and baseline

- [x] 5.1 Clear report locations in the VM before every check run (baseline probe, gate, re-run), limited to the project root with no symlink following
- [x] 5.2 Expand report patterns in the VM, copy files out one at a time under existing size caps, cap at 1,000 files and merged size at the parser cap
- [x] 5.3 Run the adaptive probe in the baseline, each run in a fresh VM; store stable set, unstable list, counts and the longest duration
- [x] 5.4 Escalate `ESCALATE(unstable-check)` without writing a cache entry; add the stability settings and a format version to the cache key
- [x] 5.5 Tests with the fake adapter: stale reports are not read, several files merge, probe stops at 2 or continues, cache key changes with settings, old entries are ignored

## 6. Reporting and tools

- [x] 6.1 Map `escalate-unstable` to `ESCALATE(unstable-check)` in the final verdict and report; list unstable tests in the report for every run
- [x] 6.2 `doctor`: validate the new policy keys and warn when a check declares no report
- [x] 6.3 Update `docs/verdict-engine-contract.md`, `docs/gate-contract.md` and `docs/policy-and-run-store-contract.md`; remove the "collection-error detection is pytest-specific" known limit

## 7. Verification

- [x] 7.1 Replay the five caddy reports and the three flake-spike runs through the new engine and confirm zero false `disappeared`; record the false-block rate (measured 10% on caddy with default parallelism, against the spike's 7%; accepted, see the note in `docs/verdict-engine-contract.md`)
- [x] 7.2 Run one real baseline with the probe on a Go repo in a VM end to end, and confirm the cache is reused on the second run
- [x] 7.3 Run the full test suite and the type checker; fix failures
