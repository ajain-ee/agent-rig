## 1. Adapter
- [x] 1.1 `SbxAdapter.reattach` and the protocol entry; event `sandbox.reattached`
- [x] 1.2 Tests with the fake `sbx`: unchanged, changed after `stop`, VM removed, id unreadable, `exec` with the old handle still `sandbox-died`

## 2. Writer VM
- [x] 2.1 `writer.vm.ensure_ready(adapter, vm, injector, closed_hosts, log)`: reattach, then injector probe and closed-host check only when the id changed; event `writer.reattached`
- [x] 2.2 Tests: no restart (no probe, no reachability call), idle restart accepted, injector failure, registry reachable, VM gone, no registries to check

## 3. Loop
- [x] 3.1 `run_loop(..., ensure_vm=None)`: call before a resumed session, keep the returned VM, map errors to `ESCALATE(infra)` with a clear reason
- [x] 3.2 `orchestrate.execute` passes `ensure_ready`
- [x] 3.3 Loop tests: red gate, idle restart, second session resumes on the new handle and goes green; two restarts; failure ends `infra`; restart during a session still `died`

## 4. Real VM
- [x] 4.1 Opt-in test: writer VM, real injector, session 1, `sbx stop`, `ensure_ready`, session 2 with `--resume`; same session id
- [x] 4.2 Opt-in negative: reopen a registry rule on the VM, stop it, `ensure_ready` raises
- [x] 4.3 Re-run the `simonw/llm` task from the failed run end to end; record the verdict

## 5. Docs
- [x] 5.1 Update `docs/writer-loop-contract.md` and `docs/sandbox-adapter-contract.md`
  - 4.1 and 4.2 are `tests/test_writer_sbx_integration.py::test_an_idle_restart_is_accepted...` and `::test_a_restarted_vm_with_an_open_install_window_is_refused` (real VM, both passed). They use `sbx stop` instead of a model session; the model resume itself was shown in 4.3.
  - 4.3 results: run `20261231T095545Z-75fc0945` (a task that forbids touching docs, to force a red `docs` gate): session 1, gate red after about 3 minutes, `sandbox.reattached` and `writer.reattached` logged, session 2 resumed the same session id and ran. The agent did not fix the docs (the task told it not to), so the run ended `ESCALATE(loop)` on the same failing set, which is the correct result. The unmodified task, run before (`20261231T095007Z-3801d9bc`), went green first time with all five checks.
  - 4.3 follow-up (closes the retry gap): run `20261231T101508Z-a663e41c`. Session 1 left docs alone, gate 1 red (`docs`, `lint`) after ~3 min, idle restart accepted (`sandbox.reattached`, `writer.reattached`), session 2 resumed the same session id, regenerated the docs, gate 2 green, `PASS-WITH-FINDINGS`, about $0.07 in total.
