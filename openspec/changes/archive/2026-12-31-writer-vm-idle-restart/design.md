## Context
Evidence, run `20261231T093527Z-fafddd00`: session 1 ended at 09:36:46, the gate ran in two fresh VMs until 09:39:41, then session 2 failed at once with `sandbox restarted before the run; command not run`. The writer VM is idle during the gate. `sbx` auto-stops an idle VM and `sbx exec` starts it again (PRD §13 item 7b measured ~35 s; the fake `sbx` in `tests/fakesbx.py` models the same). A restart gives a new `/proc/sys/kernel/random/boot_id`.

`SbxAdapter.exec` probes the boot id before and after each command (design of S3): a change means processes were killed or the VM was replaced, so the result cannot be trusted. The only accepted change is `restart()` (the install step), which returns a new handle.

What a restart can change, and what it cannot: disk (the working tree, the Claude session files) is kept; running processes are gone; per-VM network rules live in the `sbx` daemon, not the VM, and the install step already proved they survive a restart (the injector probe after `prepare`).

## Goals / Non-Goals
**Goals:**
- A red gate followed by a resumed session works even when the writer VM idled and restarted.
- Still treat every unexplained restart as a failure: during a run, before a gate or baseline command, or when the re-checks fail.
- Nothing about network trust is weakened.

**Non-Goals:**
- Preventing the idle stop (keep-alive pings). It hides the cause and costs requests.
- Relaxing `exec` for other callers.
- Recovering a session that died mid-run.

## Decisions
### D1. An explicit `reattach`, not a looser `exec` (*Proposed*)
`exec` keeps its rule. `reattach(handle)` is a separate call that reads the current boot id and hands back a handle with it. The caller decides whether that is acceptable, so the relaxation is visible in the code that makes it. *Alternative:* let `exec` accept any change. Rejected: it would also hide a restart during a gate check.

### D2. Re-prove the two things a restart could undo (*Proposed*)
After a changed boot id, before the writer runs again:
1. **Injector rule:** `injector.probe(adapter, new_handle)`, the same call `writer_vm` makes after the install restart. Without it, `claude` would hang (PRD spike finding) instead of failing fast.
2. **Install window closed:** `adapter.reachable(new_handle, host)` must be false for each `network.registries` host. It was revoked before the first session; if it is open again the agent would have network.
Either failure raises and ends the run `ESCALATE(infra)` with a message naming the check. When the id is unchanged, neither is run (no cost on the normal path).

### D3. Where it is called (*Proposed*)
In `run_loop`, at the top of the session step when `n > 1`, through an injectable `ensure_vm` callable (default none in the loop, passed by `orchestrate.execute`), so existing loop tests with scripted adapters do not change. The loop keeps the returned `WriterVM` for the rest of the run (extraction uses it).

### D4. Logging (*Proposed*)
`sandbox.reattached` (name, old and new boot id) from the adapter and `writer.reattached` (injector probed, hosts checked) from `ensure_ready` through `run.log`, so the report's reader can see that a restart was accepted and why.

### D5. A restart that is not idle (*Proposed*)
A restart *during* a session is still `SANDBOX_DIED` from `exec`'s post-run probe. A VM that is stopped and started by the agent between two of our commands cannot be told from an idle stop by boot id alone; D2 is what limits the harm (no network, injector reachable) and the disk state is the same either way.

## Risks / Trade-offs
- **A looser check in the writer path.** Mitigation: D2 re-proves network state; the gate runs in fresh VMs and judges only the extracted patch, so the writer VM is never trusted for evidence.
- **`reachable` costs a few seconds per host** and is only run after a real restart.
- **A restart while the window was meant to be open** cannot happen here: the window closed before the first session.

## Open questions
1. Should the same step run before the final extraction? Extraction follows a session at once, so no idle gap; not needed.
