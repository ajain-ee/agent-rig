## Why
A real run on `simonw/llm` (2026-12-31, run `20261231T093527Z-fafddd00`) ended `ESCALATE(infra)` right after a red gate. The writer produced a patch, the gate ran about 3 minutes in other VMs, `check:docs` was red, and the loop tried to resume the writer. The writer VM had auto-stopped while idle; the next `sbx exec` restarted it silently. `SbxAdapter.exec` compares the kernel boot id before every command and treated the new id as "sandbox restarted before the run; command not run", so the second session never started.

This is the first run that ever needed a second writer session (every earlier gate was green the first time), so the bug had not shown. It matters more now: any retry after a gate longer than about 35 s will die this way, and checks found by `init --discover` make red gates more common. The PRD (§13, item 7b) records that a `--resume` after auto-stop works, so the restart is expected between sessions; the harness only allows one planned restart (after the install).

## What Changes
- **`SbxAdapter.reattach(handle)`** (new, also in the `SandboxAdapter` protocol): reads the VM's current boot id. Same id: returns the handle. Different id: emits `sandbox.reattached` and returns a handle with the new id. Unreadable id or missing VM: raises `SandboxError`.
- **`writer.vm.ensure_ready(adapter, vm, injector, closed_hosts)`** (new): between sessions, reattach the writer VM. If the boot id changed, re-prove what a restart could have changed before trusting the VM again: the injector is reachable (`injector.probe`) and each install host (`network.registries`) is still closed (`adapter.reachable` is false). Returns the `WriterVM` with the new handle.
- **The loop** calls `ensure_ready` before every resumed session (`n > 1`). A failure ends the run `ESCALATE(infra)` with the reason, as before, but with a message that says what failed.
- **Unchanged:** `exec` still treats a boot id change *before* a command, or *during* a run, as `sandbox-died` for every caller (gate, baseline, install). A restart during a session still ends the session as `died`. Only the writer loop, between sessions, may re-attach.
- Not in this change: keeping the VM awake, changing the gate's VMs (they are fresh each time), or retrying a session that died during its run.

## Capabilities
### New Capabilities
- `writer-vm-reattach`: when and how the harness accepts a restarted writer VM between sessions, and what it re-checks first.

### Modified Capabilities
None. The existing boot id rule in `exec` is not changed; this adds an explicit, checked step before it.

## Impact
- Code: `src/harness/sandbox/sbx.py` (`reattach`), `src/harness/sandbox/base.py` (protocol), `src/harness/writer/vm.py` (`ensure_ready`), `src/harness/loop.py` (call before a resumed session), `src/harness/orchestrate.py` (wire it in).
- Tests: `tests/fakesbx.py` already models an idle restart (`exec` restarts a stopped VM); new tests in `tests/test_sandbox_adapter.py`, `tests/test_writer_vm.py`, `tests/test_loop.py`, and an opt-in real-VM test.
- Risk: a boot id change no longer always means "bad VM" in the writer path. The re-checks above are what keep that safe; see `design.md`.
