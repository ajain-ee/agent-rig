## Why

S6 ends a green run at outcome `gated`: a verified patch is stored and no one has said `PASS`. There is no branch, no cost accounting, no run-wide budget and no final report, so a developer still cannot review the result. S7 closes the MVP: it turns `gated` into a verdict, builds the branch that was gated, enforces a budget and writes the report.

Spikes on 2026-12-30 (`claude` 2.1.308 on the host, `claude-haiku-4-5`, two `--resume` chains) corrected two assumptions S6's docs made. They are recorded in `design.md` and drive the budget design:

- `total_cost_usd` is the **running total of the conversation**, not that call's cost. Summing session records overstates cost (2.8 times in a three-session chain).
- `--max-budget-usd` caps **one call only** (a resumed call with a cap below the chain total still ran 7 turns), checked per turn, so it overshoots by up to one turn.

## What Changes

- **Budget.** The host tracks the run's cost as the latest `total_cost_usd` within a resume chain, summed across chains. Before each session it passes `--max-budget-usd <budget - spent>`, and it refuses to start a session when too little is left. A session that stops on its cap is a new class `budget`, which ends the run `ESCALATE(budget)`. Budget comes from `--budget` or the path preset (`standard`, default $10). The live stream meter is not built (`exec` is batch).
- **Cost in the record.** `session-<k>.json` keeps the reported total as `cost_usd_total` and adds `cost_usd_session` (the difference from the previous value in the chain) and the per-call `usage`. Cost is always labelled `estimated` while only a subscription token is accepted.
- **Final verdict.** A `gated` run becomes `PASS` when the last gate has only *minor* findings (a fixed list: lockfile or build-config changes, opted-in protected paths, a missing secret scanner) and every check has per-test evidence, and `PASS-WITH-FINDINGS` otherwise. Every finding is still listed in the report. An escalated run keeps its S6 reason, or `budget`. The verdict is computed on the host from the stored gate record.
- **Branch builder.** On `PASS` and `PASS-WITH-FINDINGS`, the host re-runs S5's intake on `patch-<last_verified>.diff` against the base commit (so protected paths are restored exactly as the gate saw), compares the tree with the gated `tree_sha`, then commits it with git plumbing and creates `refs/heads/harness/<slug>` atomically. It never reads the VM's `.git`, never touches the working tree or `HEAD`, and never overwrites an existing branch. A tree mismatch or a failed ref update ends the run `ESCALATE(infra)` with the patch kept in the run folder. Escalated runs get no branch; the report names the last patch and the command to apply it by hand.
- **Final report.** `report.md` leads with findings, then verdict, gates, cost and time, restored paths, the agent's quoted message and the network section from the policy log. It keeps everything the S1 stub holds.
- **Docs.** Correct `docs/writer-loop-contract.md` and `docs/stories.md` (cost is cumulative; the cap is per call); add `docs/verdict-and-branch-contract.md`.
- Not in this change: `--pr`, triage and path presets (the `standard` budget is a constant), API-key credentials, the large path's per-item sessions (the cost rule handles several chains, nothing creates them yet), a live meter, an independent cost meter, validator, hidden checks.

## Capabilities

### New Capabilities
- `budget-meter`: cost rule across resume chains, the remaining-budget cap on each session, the minimum remaining budget, the `budget` session class and `ESCALATE(budget)`, and the cost fields recorded per session.
- `final-verdict`: mapping a run's outcome and gate record to `PASS`, `PASS-WITH-FINDINGS` or `ESCALATE(reason)`, and the exit code.
- `branch-builder`: building `harness/<slug>` from the stored patch on the host, with verification and the failure behaviour.
- `run-report`: the layout and safety rules of the final `report.md`.

### Modified Capabilities
<!-- None as deltas. `run-store` and the writer capabilities are also changed by the in-flight `s6-writer-loop`; this change must be applied after S6 is archived. The report stub requirement in `run-store` is superseded by `run-report`, and the session class and the loop's budget check are specified in `budget-meter`. -->

## Impact

- New code: `src/harness/budget.py`, `src/harness/verdict_final.py` (name to settle in design), `src/harness/branch.py`, `src/harness/report.py`; changes in `src/harness/writer/session.py` (cap flag, `budget` class, cost fields), `src/harness/loop.py` (budget check before each session, record cost), `src/harness/orchestrate.py` and `src/harness/cli.py` (build branch, write verdict and report, exit code), `src/harness/runstore.py` (new outcomes and events).
- Consumes S6 (`LoopOutcome`, `session-<k>.json`, `gate-<n>.json`, `patch-<n>.diff`), S5 (`intake-<n>.json` with `tree_sha`, restored paths), S3 (`policy_log`), S1 (`safefs`, run store), S2 (findings, evidence quality).
- The CLI gains `--budget <usd>`.
- Tests are host-only with the scripted session runner and a temporary git repo. One opt-in end-to-end test (`HARNESS_SBX_TESTS=1`) covers `PASS` and `ESCALATE(loop)` with reports; it costs a few cents.
- Open risks: the cap behaviour is verified on the host only, not in a VM through the injector; cost is estimated and tuning waits for real-project use.
