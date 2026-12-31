# Writer session and loop contract (from change `s6-writer-loop`)

What S7 (branch, budget, report) can rely on. Code: `src/harness/writer/`, `src/harness/loop.py`, `src/harness/orchestrate.py`. Tested on `sbx` v0.57.0, `claude` 2.1.358.

## What `harness run` does now
```
policy -> baseline (S5, cached) -> model_injector (S4) -> writer VM -> loop -> destroy VM -> stop injector
```
The loop ends with outcome `gated` (the last gate was green) or `escalate` with a reason: `loop`, `limit`, `infra`, `no-change`. The loop itself never says `PASS`. Since S7, `harness run` passes the outcome to `finalize` (see `docs/verdict-and-branch-contract.md`), which gives `PASS`, `PASS-WITH-FINDINGS` or `ESCALATE(reason)` and builds the branch; `gated` no longer reaches the user. The loop also ends `escalate` with reason `budget` (S7). Exit code: 0 for a pass verdict, 1 for an escalation, 2 for a usage error.

## Writer VM
Built from the **base commit** on the host (`writer/tree.py`): its tree plus a one-commit local `.git` (fixed identity and date, no history, no remote, dependency directories excluded). No host mount. The same install window as the gate runs first; the injector's `localhost:<port>` rule survives the restart (probed again). The agent cannot add dependencies after the window.

## Idle restart between sessions (change `writer-vm-idle-restart`)
The writer VM sits idle while the gate runs in other VMs (minutes), `sbx` auto-stops it, and the next `exec` restarts it with a new boot id. Before every resumed session (`n > 1`) the loop calls `writer.vm.ensure_ready`: it re-reads the boot id (`reattach`); if unchanged nothing else runs; if changed it probes the injector from inside the VM and checks that every `network.registries` host is **not** reachable, then continues with the new handle (events `sandbox.reattached`, `writer.reattached`). Any failure ends the run `ESCALATE(infra)` with "the writer VM could not be made ready for session N: <reason>". A restart *during* a session is still a `died` session. Verified on a real VM 2026-12-31 (run `20261231T095545Z-75fc0945`: red gate, idle restart accepted, session 2 resumed the same conversation). Before this, any retry after a gate longer than about 35 s ended `ESCALATE(infra)`.

## Patch
Extracted inside the VM against the **recorded local baseline SHA**, not `HEAD`, then read out with `copy_out_file`. Byte-identical to a diff against the base SHA, so S5 intake applies it to the real base. Iteration `n` stores `patch-<n>.diff` and `intake-<n>.json` (S5). **Build the branch from `patch-<last_verified>.diff`.**

## Run folder and events
- `session-<k>.json`: `class`, `session_id`, `subtype`, `turns`, `cost_usd` (the **running total of the whole conversation**, not this session's own cost: **never sum these**; S7 adds `cost_usd_total` (the same value), `cost_usd_session` (the difference from the previous total in the chain), `usage` (this call's own tokens) and `budget_cap_usd` (the cap this session was given)), `duration_s`, `detail`, `message` (the agent's final message, untrusted text, truncated to 2,000 chars: show it quoted), injector counters before and after.
- `gate-<n>.json` (every gate that ran): `result` (the S2 `GateResult`: status, failing set, findings, evidence quality, feedback), `restored`, `intake_findings`, `lockfile_changed`, `reran`, `notes`. `LoopOutcome.gate_record` is the last green one. **Map findings to `PASS` / `PASS-WITH-FINDINGS` from this.**
- Events: `writer.started`, `writer.session`, `writer.patch`, `loop.decision` (`n`, `decision` = `green`/`resume`/`escalate`, `reason`, extras such as `failing`, `limit`, `rejected`), `loop.ended` (`outcome`, `reason`, `detail`, `last_verified`, `iterations`).
- `report.md` (stub) lists the iterations and, for `gated`, `patch-<n>.diff`. S7 owns the final layout.

## Decisions the loop makes
| Situation | Result |
|---|---|
| Gate green | `gated`, `last_verified = n` |
| Gate red, failing set equal (as a set) to the previous red gate's | `ESCALATE(loop)` |
| Gate red, a new set, retries left | resume with a message from `feedback`, the paths the gate restored, attempts left (4,000 chars max) |
| Before a session: budget left (`budget - spent`) is under $0.50 / a session stops on its cap (`error_max_budget_usd`) | `ESCALATE(budget)`; no retry |
| Gates used = `retries + 1` (policy `paths.standard.retries`, default 3) | `ESCALATE(limit)` |
| Total turns reach 60, or 45 min wall clock (gates included), or diff over 1,500 lines (checked before any verifier VM) | `ESCALATE(limit)` |
| Empty patch, or only protected paths | not gated; one nudge; a second time `ESCALATE(no-change)`. A refusal looks like this (it is `success` with prose). |
| Rejection `agent` (symlink, submodule, exec bit, path) | resume with the reason; same rejection twice `ESCALATE(loop)` |
| Rejection `size` / `apply` / other | `ESCALATE(limit)` / `ESCALATE(infra)` / `ESCALATE(infra)` |
| Session `error_max_turns` | `ESCALATE(limit)` |
| Session timeout with new injector requests / with none | `ESCALATE(limit)` / `ESCALATE(infra)` |
| Session error, VM died, extraction failure, `GateInfra`, `BaselineInfra`, injector or credential failure | `ESCALATE(infra)` |

Limits are constants in `writer/limits.py` (design D12); only `retries` comes from the policy.

## Known limits
- `exec` is batch: no streaming output, no live meter. A hung `claude` is found by the per-session timeout (30 min cap).
- `--max-turns` is soft by about one turn per session.
- Install output outside the excluded directories (`.venv/`, `node_modules/`, ...) would enter the patch.
- The VM can reach `api.anthropic.com` directly (an `sbx` default for the `claude` image); the injector keeps the real token out, it is not a network chokepoint.
- Not run on the Gatehouse repo yet (task 9.4); limits and the 16 KiB briefing cap are untuned.
