# Verdict, branch, budget and report contract (from change `s7-budget-branch-report`)

What anyone building on `harness run` can rely on. Code: `src/harness/budget.py`, `final_verdict.py`, `branch.py`, `report.py`, `finalize.py`; the loop's budget check is in `loop.py`, the cap flag in `writer/session.py`.

## What `harness run` does now
```
policy -> budget -> baseline -> injector -> writer VM -> loop -> [save VM's policy log] -> destroy VM -> stop injector
       -> finalize: verdict -> branch (pass only) -> report.md -> run.ended
```
Exit code: 0 for `PASS` and `PASS-WITH-FINDINGS`, 1 for any `ESCALATE(...)`, 2 for a usage error (including `--budget` below the floor). `gated` is an internal loop outcome and never reaches the user.

## Budget
- **Cost is cumulative.** `total_cost_usd` in a `claude` result is the running total of the conversation (same `session_id` across `--resume`). Tried 2026-12-30 on the host (`claude` 2.1.308, `claude-haiku-4-5`): text and tool-using chains; each step equals that call's own usage. **Never sum `session-<k>.json` `cost_usd`.**
- **Spent** = for each `session_id`, the largest total; then summed across ids. Any missing or unusable cost makes spent *unknown*: no cap is passed, the floor check is skipped, and the turn and wall-clock limits still apply. The report says "unavailable".
- **The cap is per call.** `--max-budget-usd` counts one call, not the conversation, and is checked after a turn (overshoot of up to one turn). So every session gets `--max-budget-usd = budget - spent`.
- **Floor:** `MIN_SESSION_BUDGET_USD = 0.50`. Below it no session starts: `ESCALATE(budget)`. Below it a call stops after one turn with no output (observed). A session that stops on its cap (`error_max_budget_usd`, class `budget`) also ends `ESCALATE(budget)`, no retry.
- **Budget source:** `--budget`, else `paths.standard.budget_usd`, else `10.00`. A value not above the floor is a usage error (flag) or `ESCALATE(bad-policy)` (policy), before any VM starts.
- **Estimated.** Only a subscription token is accepted, so every cost is labelled *estimated*; no comparison with a bill has been made. VM-side behaviour (`claude` 2.1.358, through the injector, Sonnet) is not yet checked.
- Session record fields: `cost_usd` and `cost_usd_total` (the reported total), `cost_usd_session` (difference within the chain), `usage` (this call's tokens), `budget_cap_usd`.
- Constants: `budget.py`. Values are generous placeholders to tune on real projects.

## Verdict
From the stored records (`gate-<n>.json`, `intake-<n>.json`) of the last green iteration, never from agent text.

| Result | When |
|---|---|
| `PASS` | every check has per-test evidence and every finding is minor (or there are none) |
| `PASS-WITH-FINDINGS` | any other finding (including an unknown kind), or any check with `exit-only` or `none` evidence |
| `ESCALATE(<reason>)` | the loop's reason (`loop`, `limit`, `no-change`, `infra`) or `budget` |
| `ESCALATE(infra)` | a missing or unreadable record, a gate record that is not green, a blocking finding on a green gate, or a branch that could not be built |

Minor kinds (`final_verdict.MINOR_KINDS`): `lockfile-changed`, `build-config-changed`, `protected-path-changed` (opted in), `secret-scan-unavailable`, `baseline-still-failing`. Restored protected paths do not demote a `PASS`. Every finding, minor or not, is listed. Differs from the first PRD draft, which put a lockfile change under `PASS-WITH-FINDINGS`.

## Branch
- Only a passing verdict gets a branch. Name `harness/<slug>`: lowercase ASCII from the task's first line, `[a-z0-9-]`, at most 40 characters, `task` if empty. A taken name gets `-<last 8 hex of the run id>`; both taken is `ESCALATE(infra)`. An existing ref is never moved.
- Built from `patch-<last_verified>.diff` with the same intake as the gate (same protected, generated and may-change settings, so restored paths stay restored). The tree must equal `tree_sha` in `intake-<n>.json`, or no branch is made.
- Git plumbing only: `commit-tree` in intake's temporary object store, the new objects moved into the repository with `pack-objects` and `unpack-objects`, `update-ref` with an all-zero old value (creates only). No checkout; `HEAD`, the index, the working tree, other refs and git configuration are untouched; the writer VM's `.git` is never read; global and system git config, hooks and attribute processing are disabled. (Repository-local config still applies.)
- Commit: author and committer `harness <harness@localhost>`, date = the run's start time, message = the task's first line (control characters removed, at most 72 characters), then `Run:`, `Verdict:` and `Gated tree:` lines. No agent text.
- A failure after a green gate (tree mismatch, object copy, ref update) is `ESCALATE(infra)`; the patch stays in the run folder and the report says the gate was green. Events: `branch.built`, `branch.failed`.
- An escalation gets no branch. The report names the last `patch-<n>.diff` and a `git apply` command, marked unverified.

## Report (`report.md`)
Sections, in order: verdict line; **Findings** (or the escalation reason, detail and the patch hint); **Gates**; **Cost and time**; **Branch**; **Task** (with base commit and outcome); **The agent's message**; **Network**; **Policy**, **Checks**, **Errors**, **Notes**. Early escalations (`bad-policy`, `no-checks`) use the same layout with the sections that apply.

Quoting: the task and the agent's message (the last session's, at most 2,000 characters) are in a code fence longer than any backtick run inside; findings, subjects, history lines and hosts are in single-line code spans that cannot be closed from inside. No such text goes in a heading, a link or a commit message.

Network: the **writer VM's** policy log, saved to `network.json` just before the VM is destroyed (the report is built after the VMs are gone). The verifier VMs' logs are not stored. If the log cannot be read the section says "unavailable" and the run is unaffected.

## Known limits
- Cost and the cap were checked on the host only; the opt-in end-to-end tests (`tests/test_loop_e2e.py`, `HARNESS_SBX_TESTS=1`, `HARNESS_E2E_MODEL=1`) cover `PASS` with a branch and `ESCALATE(loop)` without one but have not been run on a real VM yet.
- The floor and the default budget are placeholders.
- The branch's object copy uses `git pack-objects | git unpack-objects`; very large patches (the intake cap is 50 MiB) were not measured.
- `ESCALATE(cannot-validate)` and `ESCALATE(blocking-finding)` are not produced by anything yet.
