## 1. Pre-checks (short, before code)

- [ ] 1.1 (Optional until the first real-project run) In a throwaway `claude` VM through the injector (`claude` 2.1.358, `claude-sonnet-5-5`), run one session and one resume with `--max-budget-usd`; record cumulative cost, per-call cap, the cap stop's JSON fields, and the cost of one realistic turn; update `design.md` D2 and D3
- [x] 1.2 Check that `prepare_candidate`'s temporary object directory can be used as an alternate, or fall back to the object copy in D8; record the answer in `design.md` D8 and open question 4
- [x] 1.3 Confirm `paths.standard.budget_usd` is parsed and reaches the run (`policy.py`); record the default in `design.md` D5

## 2. Cost and budget (pure code)

- [x] 2.1 Create `src/harness/budget.py`: spent cost per D1 (chains by session ID, unknown handling), per-session difference, remaining budget, the floor constant, cap value rounding
- [x] 2.2 Tests: one chain, two chains, unknown cost, a decreasing total (treated as unknown and noted), floor and cap values
- [x] 2.3 Budget source resolution (flag, policy, default) with validation; tests for each precedence case and a too-small value

## 3. Session and loop changes

- [x] 3.1 `writer/session.py`: add `--max-budget-usd` to `session_command`, class `SessionClass.BUDGET` for `error_max_budget_usd`, and the new record fields (`cost_usd_total`, `cost_usd_session`, `usage`, `budget_cap_usd`) with `cost_usd` kept
- [x] 3.2 `loop.py`: before each session compute remaining budget, refuse below the floor (`loop.decision` with `limit=budget`), pass the cap, map `BUDGET` to `ESCALATE(budget)`; add `budget` to the reasons in `runstore`
- [x] 3.3 Tests with the scripted session runner: cap passed on each session, floor stops before a session, cap stop ends `ESCALATE(budget)`, unknown cost falls back to limits, `error_max_budget_usd` is no longer `infra`
- [x] 3.4 `--budget` on `harness run` (usage error for a bad value, exit 2); pass the budget through `execute`

## 4. Verdict

- [x] 4.1 Create the pure verdict function (name in design D12): inputs are the loop outcome and the parsed gate and intake records; output label, reason, findings, restored paths
- [x] 4.2 Tests for each scenario of `final-verdict`: clean, minor findings only, substantive engine finding, substantive intake finding, unknown kind, exit-only evidence, restored only, escalation kept, missing record, agent claims success
- [x] 4.3 Exit codes: 0 pass, 1 escalate, 2 usage; update `cli.py` and its tests (`gated` no longer reaches the user)

## 5. Branch builder

- [x] 5.1 Spike on a temporary repo: rebuild the tree with `prepare_candidate`, create the commit in the candidate's object store, move objects into the real repo, create the ref with an all-zero old value; keep what works and note it in `design.md` D8
- [x] 5.2 Create `src/harness/branch.py`: tree check against `intake-<n>.json`, commit with the fixed identity and message, object copy, atomic ref creation, slug and collision rules, isolated git environment
- [x] 5.3 Tests on a temporary git repo: tree match, restored path absent, tree mismatch (tampered intake record), dirty working tree and `HEAD` unchanged, hooks not run, name taken, both taken, hostile slugs, ref failure leaves nothing behind
- [x] 5.4 Wire into the run: build for pass verdicts only, turn a failure into `ESCALATE(infra)` keeping the patch, log `branch.built` and `branch.failed`

## 6. Report

- [x] 6.1 Create `src/harness/report.py` with the layout of `run-report`; keep the S1 stub's content; reuse `runstore._fence` for quoting
- [x] 6.2 Escalation hint: last patch path and `git apply` command, marked unverified
- [x] 6.3 Network section from `adapter.policy_log` for the run's VMs with the normal-noise note; failure prints "unavailable"
- [x] 6.4 Tests: section order, findings before gates, escalation layout, cost lines and "(estimated)", fence escape, heading and long-message payloads, restored paths, log unavailable, stub fields present
- [x] 6.5 Replace the stub renderer in `runstore.render_report` and update tests that assert its text

## 7. Wiring and events

- [x] 7.1 `orchestrate.execute` and `cli._drive`: loop, verdict, branch, report, `run.ended`; add the new events and outcomes (`pass`, `pass-with-findings`) to `runstore`
- [x] 7.2 Make sure the VM and injector are already gone before the branch and report are built, and that a branch failure still writes a report

## 8. Docs

- [x] 8.1 Correct `docs/writer-loop-contract.md` (`cost_usd` is cumulative; the cap is per call) and the S7 bullet and S6 text in `docs/stories.md`; correct `s6-writer-loop` design D (cost) and its `writer-session` scenario if S6 is still open
- [x] 8.2 Update PRD §10 (cumulative cost and per-call cap are now tried), §7 step 16 and the `PASS-WITH-FINDINGS` list in §7 (a lockfile change is minor)
- [x] 8.3 Add `docs/verdict-and-branch-contract.md`: the verdict rule, branch naming and layout, report sections, exit codes, budget semantics

## 9. End to end

- [ ] 9.1 Opt-in test (`HARNESS_SBX_TESTS=1`): a good task on a small repo ends `PASS` or `PASS-WITH-FINDINGS` with a branch whose tree matches; a seeded task that cannot pass ends `ESCALATE(loop)` with a report and no branch
- [ ] 9.2 (Later, on a real project) run once; record cost, the floor's adequacy, cap overshoot and the network section; revisit the minor-findings list; update `design.md` open questions 2 and 3
