## Context

S3 gave VMs, S5 gave the gate, S4 gave the model path. S6 joins them into the PRD §7 loop (steps 7 to 13, without triage, validator, plugin or the verifier agent). The first implementation must be small and testable without a model, and must not weaken what the earlier stories guarantee: the host never trusts the VM, and the verdict is computed on the host from a patch it has validated.

```
 harness run
   policy ──► baseline (S5, cached) ──► model_injector (S4)
                                           │
              ┌──────── writer VM (claude image, no mount) ────────┐
              │ prepare: tree + local .git, install window, probe  │
              │                                                    │
   ┌─► session k:  claude -p [--resume]  ◄── briefing / teaching msg (stdin)
   │          │
   │   classify result ──── turns / timeout / error / died ──► ESCALATE
   │          │ ok
   │   extract patch (vs local baseline SHA) ─► copy_out_file
   │          │
   │   pre-check on host: no-change? diff size? rejection kind?
   │          │
   │   run_gate (S5: fresh verifier VMs, S2 judge)
   │          │
   │   decide ── green ──► gated (S7 builds the branch)
   │          ── red, same failing set ──► ESCALATE(loop)
   │          ── red, limits hit ──► ESCALATE(limit)
   └────────── red ──► teaching message
              └────────────────────────────────────────────────────┘
   destroy writer VM, then stop injector
```

**Spike evidence (2026-12-30, `sbx` v0.57.0, `claude` 2.1.358, Haiku, a toy repo in `/tmp/spike`):**

| Fact | Evidence |
|---|---|
| A `claude` VM with no mount, a copied tree and a local one-commit `.git` supports a full edit session; `git add -A && git diff --cached --binary` gives a clean patch that `copy_out_file` returns | spike A |
| A diff against the VM's own baseline commit is byte-identical to a diff against the host's base SHA (blob hashes depend on content only, `--full-index`), and `prepare_candidate` accepts it | spike D |
| The `claude` image has `python3`, `git`, `uv` 0.14 and `curl`, but no `pytest` | spikes A, E |
| `--resume <session_id>` in the same VM keeps context. The JSON result has `session_id`, `total_cost_usd`, `num_turns`, `subtype`, `is_error`, `terminal_reason`, `stop_reason`. Costs were $0.030 and $0.040 for two sessions | spike B |
| `error_max_turns`: exit code 1, JSON still on stdout, `is_error` true, `num_turns` 2 under `--max-turns 1` (the cap is soft by about one turn) | spike C |
| With the injector stopped, `claude` printed nothing until the in-VM `timeout` killed it (exit 124, `TIMED_OUT`); no `claude` process was left | spike C |
| A 25 s tool call with no model traffic finished normally. Silence in `Activity` looks the same as a hang | spike C |
| Registry window, `uv pip install`, revoke, `restart`: the injector's `localhost:<port>` rule survived, `probe` passed, `/work` and `.venv` intact, `pip install` blocked | spike E |
| An agent that runs `git commit` in the VM still yields the right patch against the recorded SHA (`HEAD` moved, diff correct); a file written outside `/work` is not in the patch | task 1.3 |
| An empty patch, or one that only touches protected paths, is accepted by intake with no changes; an executable bit is rejected | spike D |
| The VM can reach `api.anthropic.com:443` directly (an `sbx` default for the `claude` image). A fake token there gets Anthropic's own `401`; `sbx` injects no credential (`SBX_CRED_ANTHROPIC_MODE=none`, no secrets stored) | route check |

## Goals / Non-Goals

**Goals:**
- `harness run "<task>"` on a repo with a policy ends `gated` for a good task and `ESCALATE(loop)` for a task that cannot pass, with a report (the PRD's end-to-end acceptance test, minus the branch).
- Every escalation has a reason and the facts behind it in `run.jsonl`.
- The loop logic is testable without a model or a VM.
- Nothing from the writer VM reaches the gate except a validated patch, and nothing from the VM reaches a teaching message.

**Non-Goals:**
- Branch building, the final `PASS` verdict, cost caps and the budget meter (S7).
- Triage, validator, harness plugin, OpenSpec scenarios, hidden checks, the large path.
- Streaming the agent's output or a live meter (the adapter's `exec` is batch).
- Parallel baseline and writer, parallel runs beyond what S4 already allows.
- Letting the writer install new dependencies after the window.

## Decisions

### D1. No bind mount; the host builds the tree and a one-commit `.git` (*Decided, tried*)
The writer's VM gets `materialize_commit(repo, base_sha)` plus a `.git` created on the host in the same temp directory (`git init`, `info/exclude`, one commit with a fixed identity and date, `GIT_CONFIG_GLOBAL=/dev/null`), copied with `prepare`. The host records the commit's SHA.
- *Why:* a bind mount lets a hostile agent write `.git/hooks` or files on the host. A host-built commit means the baseline cannot be forged, `prepare` needs no change, and the VM holds no history or remotes.
- *Alternative:* `git init` and commit inside the VM after the copy. Rejected: `prepare` copies and installs in one call, and a commit made after install would absorb the install's changes and break the diff.
- *Alternative:* ship the repo's own `.git` so the base SHA exists in the VM. Rejected: history can be large and hold secrets, and the spike shows it is unnecessary.
- The tree is the gate's baseline tree, not `git archive` (which honours `export-ignore` and `export-subst`).

### D2. Extract against the recorded baseline SHA, not `HEAD` (*Decided*)
The S5 extraction script takes a SHA argument already. S6 passes the host-recorded local baseline SHA. An agent that commits or resets in the VM cannot change the diff's base, and the host's intake still has the final word: a patch that does not apply to the real base is rejected with kind `apply`.
- The VM's repository configuration is untrusted but runs only inside the VM; the script already passes `--no-ext-diff --no-textconv`.

### D3. Install window for the writer, same sequence as the gate (*Decided, tried*)
Registries open for `install`, revoke, restart, probe closed, then probe the injector. The agent can run the project's tests but cannot add dependencies later. Dependencies the agent needs must be in the lockfile at base. If it edits the lockfile, the gate's own install catches it (S5).
- *Why not leave registries open:* a small exfiltration channel (GET paths) for no verified gain.
- *Open:* some tasks need a new dependency. They end `ESCALATE(loop)` or the agent works around it. Measure in the pilot (Open question 2).

### D4. Install output must not enter the patch (*Decided*)
`.venv/`, `node_modules/` and `__pycache__/` go into the VM-local `info/exclude`. A repo that installs elsewhere (a different directory name) would have its install output in the patch; the size and secret checks on the host are the backstop, and the failure is visible. The host's gate installs in its own VM, so the exclude list affects only extraction.

### D5. Briefing from the base commit, on stdin (*Decided, one check pending*)
Task text, then `AGENTS.md` and `CLAUDE.md` from `git show <base>:<file>`, each under a heading that says it is repository content. 16 KiB cap each. Sent on standard input: no argv size limit, nothing in the host's process list. The writer is hostile-capable anyway, so quoting repo text is not a trust change; it is the only way the files reach a session that runs `--setting-sources ""`.
- *Confirmed (task 1.1):* `claude -p` reads a 40 KiB prompt from stdin in the `claude` image (`PONG` came back, one turn).

### D6. Session classification table (*Decided*)
| Result | Class | Loop action |
|---|---|---|
| `subtype: success`, `is_error: false` | `ok` | extract, pre-check, gate |
| `error_max_turns` | `turns` | `ESCALATE(limit)` |
| `RunState.TIMED_OUT`, injector counted requests this session | `timeout` | `ESCALATE(limit)` |
| `TIMED_OUT`, no requests this session | `timeout` | `ESCALATE(infra)` (the injector hang from spike C) |
| `SANDBOX_DIED` | `died` | `ESCALATE(infra)` |
| any other `is_error`, non-JSON, or non-zero exit with no result | `error` | `ESCALATE(infra)` |
Parse stdout as JSON first and use the exit code only as a fallback. The cost field is the conversation's **running total** (cumulative across `--resume`, tried 2026-12-30), so S7 takes the latest per session ID and never sums.
- *Refusals (task 1.2, observed):* a request the model declined came back as `subtype: success`, `is_error: false`, `stop_reason: end_turn`, `terminal_reason: completed`, `safety_stops: 0`, with the refusal as prose in `result`. A refusal is therefore **not distinguishable from `ok`**. It reaches the loop as a session that changed nothing and takes the `no-change` path (D9), whose report includes the agent's final message. Any unknown non-`ok` shape is still `error`, a hard stop.
- The turn cap is soft by about one turn; the loop treats `num_turns` from the result as truth and stops on `error_max_turns`.

### D7. A timeout is classified from facts, not guessed (*Decided*)
Both a slow session and a dead injector end `TIMED_OUT`. The loop compares `Activity.requests` at the start and end of the session. No new requests means the model was never reached (infra); some means the session ran out of time (limit). It does not try to tell a hung `claude` from a long tool call, because the activity age cannot (spike C). The start-up probe already catches the common injector failure.

### D8. Loop equality: consecutive failing sets (*Decided*)
Red and the failing set equals the previous red gate's set means `ESCALATE(loop)`. A, B, A is not caught by this rule; the retry limit bounds it. This follows the PRD ("same as the previous gate"). An empty failing set on a red gate compares equal to itself, which is the safe direction.

### D9. An empty effective patch is a red iteration, not a pass (*Decided*)
Without this, a writer that does nothing on a green-baseline repo gets a green gate (spike D). The pre-check calls `prepare_candidate` on the host (no VM, scanner off) to read the changed paths after restoration. No changes means no gate: failing key `no-change`, one resume ("no change was detected"), a second time ends `ESCALATE(no-change)`.
- *Alternative:* escalate at once. Rejected: an agent sometimes stops with a question or a plan; one nudge is cheap.
- *Alternative:* reuse `loop` as the reason. Rejected: a reader of the report should see that nothing was changed.
- The pre-check also gives `diff_size` for the limit before any verifier VM is created. The gate runs intake again; that is cheap, and it keeps S5 unchanged.

### D10. `PatchRejected` is split by kind (*Decided*)
`agent` (symlink, submodule, unsafe path, executable bit) is red with the reason in the teaching message; `size` is a limit; `apply` is infra. The kind is a small change to S5's exception (spec delta in `patch-intake`). A repeated identical `agent` rejection ends `ESCALATE(loop)` through D8, using the key `patch:<detail>`.

### D11. The teaching message names what the gate undid (*Decided*)
The gate restores protected paths in its own copy; the writer's tree still has the agent's edit, so tests pass locally and fail in the gate with no visible reason (spike D). The message therefore adds "these paths were reverted to their base content and are protected: …" from `intake.restored` (host-computed path names). This extends the S5 contract's "feedback is the only text" with one more host-computed fact. Cap 4,000 characters.

### D12. Limits are constants first (*Decided; values to tune*)
| Limit | Value | Source |
|---|---|---|
| Gates | `retries + 1`; `retries` from `paths.standard.retries`, else 3 | policy, then default |
| Total turns | 60 (each session gets the remainder) | constant |
| Wall clock | 45 minutes from the first session, gate time included | constant |
| Per-session timeout | min(30 minutes, remaining wall clock) | constant |
| Diff size | 1,500 changed lines (S5's `diff_size`) | constant |
Triage and path presets are deferred, so `standard` is the only path. Policy keys for turns, wall clock and diff size are a later change to S1; constants live in one module with tests.

### D13. The seam for testing: a session runner (*Decided*)
The loop takes a `run_session(...)` callable (default: the real one built on `adapter.exec`) and the gate function. Loop tests script sequences (`ok` with patch A, red, `ok` with patch B, green; `no-change` twice; `error_max_turns`; timeouts with and without traffic) against `tests/fakesbx.py` and a stubbed gate, with no model. One opt-in end-to-end test (`HARNESS_SBX_TESTS=1`) uses the real `claude` with the cheap model on a toy repo; a second, a seeded task that cannot pass, ends `ESCALATE(loop)` (the acceptance test, which costs a few cents).

### D14. Baseline before the writer, sequential (*Decided*)
Simple, and a cached baseline makes it cheap on a second run. Overlapping the baseline with the first session saves minutes on a cold run and adds threads and a second failure path; deferred.

### D15. Outcome `gated` until S7 (*Decided*)
S6 cannot say `PASS` without findings mapping and the branch. `gated` records "last gate green, patch `patch-<n>.diff` stored". S7 turns it into `PASS` or `PASS-WITH-FINDINGS`, builds `harness/<slug>`, and adds cost.

### D16. `api.anthropic.com` is reachable from the VM directly (*Noted, not a decision*)
The injector keeps the real token out of the VM but is not a network chokepoint for the model API. The VM holds only the fake, so this is not a leak; no change here. Record it in the threat notes and in `docs/model-injector-contract.md`, and re-check it when `sbx` changes.

## Risks / Trade-offs

- **A hung `claude` and a long tool call look the same until the timeout** → hard per-session timeout, probe at start, activity counters after a timeout (D7). A genuinely stuck session costs up to 30 minutes.
- **Install output outside `.venv/` leaks into the patch** → exclude list (D4), size cap, visible failure; refine per language later.
- **The agent cannot add dependencies** → measured in the pilot; if common, a later change adds a second window or a policy key.
- **`--max-turns` is soft** → accepted; the cap on the turn total is approximate by one turn per session.
- **A refusal looks like success** → it produces no patch, so it ends `ESCALATE(no-change)` after one nudge; the agent's message is kept in `session-<k>.json` for the report.
- **Subscription cost is real and unbounded until S7** → turn and wall-clock limits bound it; S7 adds a cost cap. Do not run the end-to-end test in a loop.
- **A rejected patch repeated costs sessions** → D8 and the retry limit bound it.
- **Placeholder limits may be wrong** → constants in one place, recorded in `loop.decision` so the pilot can tune.
- **Same-failing-set check can be fooled by renaming** → the retry limit is the backstop.
- **The extra intake pass duplicates work** → small and host-only; revisit only if profiling shows it matters.

## Migration Plan

Additive except for the `harness run` ending. Today it ends `started`; after this change it runs the loop, so existing `test_cli` expectations for a loaded policy change (the run now needs `sbx` and a credential; `--no-writer` or a test seam keeps unit tests offline). `PatchRejected` gains a `kind` attribute with a default, so existing callers keep working. Rollback: remove `src/harness/writer/` and `loop.py`, restore the CLI's final branch, drop the new events.

## Open Questions

1. ~~**Refusals.**~~ Resolved (task 1.2): a refusal is an ordinary success result; the loop sees it as no change (D6, D9).
2. **New dependencies.** How often does a task need a package the lockfile lacks? Decides whether D3 needs a second window.
3. **Limit values** (D12) and whether turns, wall clock and diff size become policy keys.
4. **Does a full session need a path outside the injector's allowlist** (tools, subagents)? The toy sessions used only `/v1/messages`; confirm on a real repo in the end-to-end run.
5. **Where does the agent's final message go in the report?** It is untrusted text; S7 should show it quoted and truncated, never as instructions.
6. **Large briefings.** Is 16 KiB per file the right cap? Measure on the Gatehouse repo.
7. **Reasons list.** `no-change` is new. Is `ESCALATE(cannot-validate)` or a PRD change needed for "the agent says the task is impossible"? Not now; the `no-change` and `loop` reasons cover it in the MVP.
