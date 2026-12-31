## Context

S6 ends a green run with outcome `gated`. The run folder then holds `patch-<n>.diff`, `intake-<n>.json` (with `tree_sha` and the restored paths), `gate-<n>.json` (the engine result, intake findings, lockfile flag, flaky re-runs, notes) and `session-<k>.json`. `harness run` destroys the writer VM and stops the injector before it returns, so the VM-destroy bullet of story S7 is already done. Cost accounting, the branch, the verdict and the final report are missing.

Facts that shape this design (spikes 2026-12-30, `claude` 2.1.308 on the host, `claude-haiku-4-5`):

| Fact | Evidence | Consequence |
|---|---|---|
| `total_cost_usd` is the running total of the conversation across `--resume` | text chain 0.0418, 0.0444, 0.0469; tool chain 0.0227, 0.0318, 0.0463; each step equals that call's own usage at haiku prices | do not sum session records; S6's "sum them" is wrong |
| `usage` in the result is per call | output tokens 61, 53, 38 | usable as the non-cumulative signal |
| `session_id` is unchanged by `--resume` | same id in all three results | a chain is the set of results with one `session_id` |
| `--max-budget-usd` caps one call, not the chain | a resumed call with cap 0.015 and chain total 0.046 ran 7 turns and stopped at its own 0.0174 | pass `budget - spent` to each session |
| The cap is checked after a turn | 0.0174 against 0.015; 0.0062 against 0.004 | overshoot of up to one turn; a floor is needed |
| A cap stop has `subtype: error_max_budget_usd` and no `result` text | cap runs C3, C4 | `session.py` maps it to infra today; it needs its own class |
| Cost of the first call varies with cache state | 0.042 then 0.022 for the same prompt | cost is an estimate, and the floor is only a rough guard |

Not tested: the VM with `claude` 2.1.358 through the injector, `claude-sonnet-5-5`, a bill. Credentials are subscription-only (`injector/credential.py` rejects `sk-ant-api…`), so every cost is *estimated*.

`prepare_candidate` (S5) builds the gated tree in a temporary index and object directory, **restores protected paths inside it**, and returns `tree_sha`. Replaying the raw `patch-<n>.diff` with `git apply` would not reproduce that tree whenever a protected path was restored.

## Goals / Non-Goals

**Goals:**
- A run-wide budget that is enforced where the host can enforce it (before each session, and as a per-call cap), with exact semantics for cumulative cost.
- A verdict computed on the host from stored records, with one clear rule for `PASS`.
- A branch that is exactly what was gated, built without touching the user's working tree, `HEAD` or the VM's `.git`.
- A report a reviewer can read from the top: findings first, nothing from the agent rendered as instructions.

**Non-Goals:**
- `--pr`, triage and path presets, API-key support, a live meter, an independent cost meter, the large path's per-item sessions, hidden checks, a validator, `ESCALATE(cannot-validate)` and `ESCALATE(blocking-finding)` (nothing produces them yet).

## Decisions

### D1. Cost is the latest total per chain, summed across chains (*Decided, verified*)
`spent = Σ over session_ids of the last total_cost_usd in that chain`. With the MVP's single chain, `spent` is the last session's `total_cost_usd`. The per-session figure (`cost_usd_session`) is the difference from the previous total in the chain (the first is its own total), and it is recorded, never used for decisions. A missing or non-numeric cost counts as unknown: `spent` becomes `None`, the report says "cost unavailable", and the budget check falls back to turns and wall clock (see D3).
*Alternative:* sum `usage` tokens and price them. Rejected: needs a price table that drifts, and the reported cost already is that calculation.

### D2. The cap passed to each session is the remaining budget (*Decided, verified*)
`--max-budget-usd <budget - spent>` is added to every session command. This is the only mechanism that works inside a batch `exec`. Overshoot is up to one turn, so a breach is detected after the money is spent; the report says so. Rounded to 4 decimals, never below the floor (D3).
*Alternative:* check only between sessions. Rejected: one session can spend the whole run's budget unbounded by anything but turns.

### D3. A floor on the remaining budget (*Decided, value is a placeholder*)
Before a session starts, `remaining < MIN_SESSION_BUDGET_USD` ends the run `ESCALATE(budget)` with no session started. Placeholder `0.50` (generous on purpose: a session cut off after one turn wastes more than it saves), a constant in `budget.py`, recorded in `loop.decision`. A smaller cap stops after one turn with no output (observed with a $0.004 cap), which wastes a session. The value is unmeasured for Sonnet on a real repo; task 9 measures it. If `spent` is unknown (D1), the floor check is skipped and no cap is passed beyond the first session's value.

### D4. A session that stops on its cap is class `budget` (*Decided*)
`error_max_budget_usd` maps to `SessionClass.BUDGET`, which the loop turns into `ESCALATE(budget)` with the detail "the budget of $X was used (spent $Y, estimated)". It does not retry: if the cap fired, the next session has less than the floor. It is not infra, and it is not `limit` (limits are the loop's own caps).
*Alternative:* reuse `limit`. Rejected: the PRD lists `budget` as its own reason and the reviewer needs to know money, not turns, ran out.

### D5. Where the budget comes from (*Decided*)
`--budget <usd>` on `harness run`, else the `standard` path's `budget_usd` from the policy if set, else the constant `10.00` (more generous than the PRD §8 standard preset of 5; cost tuning waits for real-project use). The value must be a finite number above zero and above the floor, or the run ends `ESCALATE(bad-policy)`-style with an error before any VM starts (a CLI usage error for the flag; `bad-policy` for the policy value). `paths.standard.budget_usd` is already parsed (`PathPolicy.budget_usd`, a non-negative number); a value not above the floor ends `ESCALATE(bad-policy)` before any VM starts (task 1.3, tested in `test_cli.py`).

### D6. Session record fields (*Decided*)
`session-<k>.json` gains `cost_usd_total` (as reported), `cost_usd_session` (D1), `usage` (per call, as reported, bounded keys only) and `budget_cap_usd` (what was passed). The existing `cost_usd` field is kept with the same value as `cost_usd_total`, and `docs/writer-loop-contract.md` is corrected to say it is cumulative. Readers must not sum it.

### D7. What counts as `PASS` (*Decided: minor findings are tolerated to start with*)
For a run with outcome `gated`, read the last green `gate-<n>.json` and the matching `intake-<n>.json`. Findings are split by a fixed list in one place:

```
minor (listed in the report, do not demote):   lockfile-changed, build-config-changed,
                                               protected-path-changed (opted in), secret-scan-unavailable,
                                               baseline-still-failing
substantive (demote to PASS-WITH-FINDINGS):    flaky, skipped-test, disappeared-test, secret, zero-tests,
                                               secret-scan-failed, not-evaluable, per-test-comparison-unavailable,
                                               any finding not on the minor list

gated ── any substantive finding, or any check with evidence exit-only / none ──► PASS-WITH-FINDINGS
      └─ otherwise (no findings, or only minor ones)                           ──► PASS
```
Restored protected paths do not demote a `PASS`: the agent's change was undone and the report says so. **Every finding, minor or not, is shown in the report's findings section**, so a `PASS` with minor findings still lists them. An unknown kind defaults to substantive, so a new finding kind can only make the verdict stricter. This differs from PRD §7, which puts a lockfile change under `PASS-WITH-FINDINGS`; PRD §7 is updated (task 8.2). The minor list is a constant and is expected to change after real-project use.
*Alternative:* strict, any finding demotes. Rejected on review: most real runs would land in `PASS-WITH-FINDINGS` and the label would stop carrying information.

### D8. Branch builder reuses intake (*Decided; spike in task 5.1*)
The builder calls `prepare_candidate(repo, base_sha, patch-<last>.diff, <same protected, generated, may_change as the gate>)`, compares its `tree_sha` to the one in `intake-<last>.json`, and stops on a mismatch. It then:
1. creates a commit in the candidate's temporary object store with `commit-tree` (parent = base commit, fixed author and committer identity `harness <harness@localhost>`, committer date = the run's start time, message from D9),
2. copies the objects reachable from that commit and not in the repo into the user's object store (`rev-list --objects` into `pack-objects`, into `unpack-objects`), and
3. creates the ref with `git update-ref refs/heads/harness/<slug> <commit> 0000…` (an all-zero old value means "must not exist", so creation is atomic and never overwrites).

It never runs `checkout`, `reset`, `worktree` or any command that moves `HEAD`, the index or the working tree, and never reads the VM's `.git`. The git environment is isolated as intake does (no global or system config, no hooks, no attribute processing).
*Alternative:* re-run `git apply --cached` against the real repo's own temporary index. Rejected: it would re-implement the restoration rules and drift from what the gate saw.
*Spike result (task 1.2/5.1, 2026-12-30):* the object copy works as written. The candidate's object directory is not needed as an alternate; `rev-list --objects <commit> --not <base>` into `pack-objects --stdout` into `unpack-objects` in the real repository moved 4 objects, `update-ref` created the branch, `HEAD`, the status and `fsck` were unchanged, and a restored `conftest.py` was the base version. `Candidate.git_env` (a read-only property) exposes the isolated environment.

### D9. Branch name and commit message (*Decided*)
Slug: lowercase ASCII from the task's first line, non-alphanumeric runs become `-`, trimmed, at most 40 characters, `task` when empty; checked with `git check-ref-format`. Name `harness/<slug>`. If the ref exists, retry as `harness/<slug>-<last 8 hex of the run id>`; if that exists too, `ESCALATE(infra)`. The commit message is the first line of the task (at most 72 characters, control characters removed), then a blank line, then `Run: <run-id>`, `Verdict: <verdict>`, `Gated tree: <tree_sha>`. No agent text goes into the commit message.

### D10. No branch on an escalation (*Decided*)
Only `PASS` and `PASS-WITH-FINDINGS` get a branch, as in PRD §7. An escalated run keeps `patch-<n>.diff` files in the run folder; the report names the last one and prints the command to apply it by hand (`git apply <run folder>/patch-<n>.diff`, on a checkout of the base commit). A `-wip` branch would blur "this branch is what was gated" and would put unverified code under `harness/` next to verified code.

### D11. Branch failure after a green gate is `ESCALATE(infra)` (*Decided*)
A tree mismatch, a failed object copy or a failed ref update ends the run `ESCALATE(infra)` with the reason and keeps the patch. The report says the gate was green and the branch could not be built, so the reviewer can apply `patch-<n>.diff` by hand. It never prints `PASS` without a branch.

### D12. Where the verdict is computed (*Decided*)
A new pure function maps `(LoopOutcome, gate record, intake record)` to a `Verdict(label, reason, findings, summary)`; the branch builder and the report take that as input. `cli._drive` calls: loop result, then verdict, then branch (for pass verdicts; may turn the verdict into infra), then report, then `run.ended`. Exit codes: `PASS` and `PASS-WITH-FINDINGS` 0, any `ESCALATE` 1, a usage error 2. (S6's `gated` exit code of 0 is replaced; `gated` no longer reaches the user.)

### D13. Report layout and untrusted text (*Decided*)
`report.md`, in order: title and verdict line; **Findings** (engine and intake findings, each with its check and subjects; for an escalation the reason and the loop's detail); **Gates** (one line per iteration from the history, with `restored` paths and flaky re-runs); **Cost and time** (`spent`, labelled "estimated" while the credential is a subscription token, the budget, per-session lines, wall time from the events, a note when overshoot is possible); **Branch** (name, commit, how to inspect it, or why none); **Task**; **Agent's message** (quoted); **Network** (from `adapter.policy_log`, host, allowed or blocked, rule, count, with the note that blocked `…:443 forward` entries and `…docker.internal` aliases are normal); **Policy and checks** (everything the S1 stub held). The agent's message is truncated to 2,000 characters and placed in a code fence longer than any backtick run in it (the existing `_fence`), after a line saying it is the agent's own words and unverified. Task text and finding messages use the same fencing. Nothing from the agent or the repo is placed in a heading, a link or a commit message. Network section: the policy log can only be read while the VM exists, and the report is built after the VMs are gone, so `orchestrate` saves the **writer VM's** log to `network.json` just before destroying it (a failed call stores the error and never fails the run). The verifier VMs' logs are not stored (a later change can store them from the gate); the section says "unavailable" when there is no usable file. Short quoted text (findings, subjects, history, hosts) uses single-line code spans; the task and the agent's message use fences.

### D14. Seams for testing (*Decided*)
The cost and budget logic is pure (`budget.py`): functions over a list of session results. The loop already takes a `session` callable; tests script cost sequences and a cap stop. The verdict and report are pure functions over parsed JSON. The branch builder is tested against a temporary git repo with a real `prepare_candidate`. One opt-in end-to-end test (`HARNESS_SBX_TESTS=1`) covers a `PASS` with a branch and an `ESCALATE(loop)` without one.

## Risks / Trade-offs

- **The budget is enforced after the money is spent** (batch `exec`, per-turn cap) → the floor, the per-call cap and the report note "can overshoot by one turn"; a turn on Sonnet with a large prompt may cost more than the floor.
- **All cost is estimated** (subscription credential) → labelled everywhere; the cap is a guard against runaway use, not a bill control.
- **The floor value is a guess** → constant in one place, in the event log, measured in task 9.
- **The minor-findings list is a judgement** (D7): a missing secret scanner counts as minor to start with, which may let a run through that a stricter team would stop → every finding is still listed in the report, and the list is one constant to tighten.
- **Reusing intake couples the branch to S5's internals** → one call site, a tree-SHA check that fails loudly if the gate and the builder ever disagree.
- **Branch names are visible in the user's repo** → refs are created only under `refs/heads/harness/`, never overwritten, and listed in the report.
- **A hostile task or agent text reaching the report or a commit** → fencing, no agent text in commit messages or headings, tested with backtick and heading payloads.
- **Cap behaviour verified on the host only** → the end-to-end test records the VM-side cost and cap stop once.

## Migration Plan

Additive on the loop and session record, but `harness run` no longer ends in `gated`: it ends in a verdict, so `test_cli` and loop tests that assert `gated` change. `cost_usd` keeps its name and value; only its meaning in the docs changes. This change's specs are all new capabilities, so it does not conflict with `s6-writer-loop` at archive time and can be applied while S6 waits for its real-repo run (task 9.4 there). Archive S6 first if both are ready, since the run-store stub requirement is superseded by `run-report`. Rollback: remove `budget.py`, `branch.py`, the verdict and report modules, revert the loop, the session command and the CLI; run folders written by S7 stay readable.

## Open Questions

1. ~~**D7 and D10.**~~ Decided: minor findings are tolerated (fixed list); an escalation gets no branch. Revisit the minor list after real-project use.
2. **The floor** (D3) and the default budget (D5) are generous placeholders (0.50 and 10.00). Tune on a real project later; cost is not a concern for now.
3. **Does `--max-budget-usd` behave the same in the VM, with `claude` 2.1.358 and the injector?** Deferred to the first real-project run (task 1.1 is optional until then).
4. ~~**Can `prepare_candidate`'s object directory serve as an alternate?**~~ Not needed: the pack copy works (D8).
5. ~~**Is `paths.standard.budget_usd` a policy key?**~~ Yes: `PathPolicy.budget_usd` exists in `policy.py` (non-negative number). Task 1.3 confirms it reaches the run; a zero or too-small value is rejected by D5.
6. **When an API key is supported**, cost can be labelled exact; that change owns the label switch.
