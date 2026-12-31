## 1. Verify remaining `sbx` facts (design D8, D9)

- [x] 1.1 Record exact `sbx` JSON shapes as pinned fixtures: `diagnose --json` (ids `authentication`, `global-network-policy`, `daemon`, `virtualization`, `binary-version`), `ls --json`, `policy ls --json` (default-deny-all rule)
- [x] 1.2 Verify on a throwaway VM: `sbx policy allow network --sandbox <name> <resource>` works before the first exec; `localhost:<port>` is accepted; per-sandbox allow does not affect a second VM; `sbx policy log <name>` machine format (use JSON if available)
- [x] 1.3 Verify `sbx create --name` accepts `harness-<run id>-<role>-<n>` within the 63-character limit and that `sbx create` with no path gives no mount
- [x] 1.4 Write down findings in `design.md` (replace "to verify" wording); if a fact contradicts a decision, stop and revise the design before coding

## 2. Types, errors and capabilities (sandbox-adapter spec; design D1, D7)

- [x] 2.1 Create `src/harness/sandbox/` with `base.py`: `SandboxAdapter` protocol, `SandboxHandle`, `ExecResult` (reuse S2 `RunState`), `Capability` enum, `PolicyEntry`
- [x] 2.2 Define typed errors: `SandboxError`, `CapabilityError` (lists missing names), `CopyError` (carries `sbx` exit code and message), `UnsafeFileError`
- [x] 2.3 Implement `require(adapter, needed)` and the harness required set
- [x] 2.4 Add the `Runner` seam (`run(argv, input, timeout) -> rc, stdout, stderr`) and a scripted fake runner for tests

## 3. `sbx` adapter: lifecycle (design D6, D8)

- [x] 3.1 Implement `create` (name rule, no mount, record boot id on the handle, apply per-sandbox network allow before first exec)
- [x] 3.2 Implement idempotent `destroy`, `state`, `destroy_prefix`, `policy_log`
- [x] 3.3 Add `sandbox.creating`, `sandbox.created`, `sandbox.destroyed` to `runstore.EVENTS`; log write-ahead before create
- [x] 3.4 Add a context manager that destroys on exit and error; make the CLI convert SIGINT and SIGTERM so it runs
- [x] 3.5 Unit tests: naming, write-ahead order, destroy twice, destroy on error, prefix cleanup (fake runner)

## 4. `sbx` adapter: exec and run state (check-execution spec; design D2, D3, D4)

- [x] 4.1 Implement `exec` with separate stdout and stderr, concurrent draining, per-stream cap and `truncated`
- [x] 4.2 Wrap commands in `timeout -k <grace> <limit>`; add the hard host deadline backstop (kill client, `sbx stop`, `timed-out`)
- [x] 4.3 Implement the boot id probe before and after; refuse to run on a changed id; probe failure gives `sandbox-died`
- [x] 4.4 Implement the classification rule (`124`/`137` and elapsed at least the limit gives `timed-out`; otherwise `exited`)
- [x] 4.5 Unit tests with the fake runner: inner exit 125, 127, 124 early, 143 with boot id change, probe failure, hung client, output flood, stderr notice

## 5. File transfer (sandbox-file-transfer spec; design D5)

- [x] 5.1 Implement `copy_out_file` for one named file into a fresh `0700` host directory using `safefs`; refuse unsafe names
- [x] 5.2 Implement host verification in `transfer.py` (`lstat`, regular file, size cap, no-follow read, delete on refusal)
- [x] 5.3 Implement `copy_in` and typed copy errors
- [x] 5.4 Unit tests: symlink (pointing at a host canary), directory, oversized, missing file, unsafe name, partial content never returned

## 6. `harness setup` (harness-setup spec; design D9)

- [x] 6.1 Implement the check registry and report format (pass, warn, fail, hint; exit 0 or 1)
- [x] 6.2 Implement checks: `sbx` present and version, `diagnose --json` (daemon, virtualization, authentication), deny-all, smoke test, leftover VMs
- [x] 6.3 Add the `setup` subcommand to `cli.py`
- [x] 6.4 Unit tests with pinned JSON fixtures: each failing check and its hint, newer-version warning, skipped dependent checks, smoke test cleanup on failure

## 7. Integration tests, marked `sbx` (design D10)

- [x] 7.1 Add the `sbx` pytest marker, skipped unless `sbx` is installed and `HARNESS_SBX_TESTS=1`
- [x] 7.2 Real-VM tests for each spec scenario that depends on `sbx` behaviour: lifecycle, inner 125/127/124 exits, stop mid-exec, remove mid-exec, in-VM timeout kills children and TERM-ignorers, output flood
- [x] 7.3 Hostile-VM tests: planted symlink to a host canary on copy-out, oversized file, copy-in with a host symlink
- [x] 7.4 Network tests: blocked host in the policy log, per-sandbox allow does not leak to a second VM
- [x] 7.5 Confirm no `harness-*` VM remains after the suite

## 8. Documents and contract

- [x] 8.1 Write `docs/sandbox-adapter-contract.md` (interface, `run_state` rules, copy-out rules, naming, what S4, S5, S6, S7 may rely on, known limits and untested items)
- [x] 8.2 Update `docs/stories.md` S3 (extra operations named; model canary and credential check moved to S4) and S4 (gains the credential check and canary in `harness setup`)
- [x] 8.3 Update PRD §6 wording ("five operations" becomes core five plus named extras) and the `harness setup` row in §9
- [x] 8.4 Run the full unit suite (`uv run pytest`) and the integration suite on this machine; record the results in the change notes

## Verification results (2026-12-26, macOS, `sbx` v0.57.0)

- Unit suite: `uv run pytest` gives 275 passed, 25 skipped (the `sbx` tests, opt-in). 160 tests existed before this change.
- Integration suite: `HARNESS_SBX_TESTS=1 uv run pytest tests/test_sbx_integration.py` gives 25 passed in about 2m15s. `sbx ls` shows no VMs afterwards.
- `harness setup` on this machine: 7 of 7 checks pass.
- Two full-suite runs hung early in the session, with no output, and could not be reproduced in 6 further full runs and 25 repeated runs of the new tests. Cause unknown; the likely suspect is the environment (piped `uv run`), not a test.
- Found and fixed while building: `create` would have removed a pre-existing VM with the same name after a failed create (now refused up front, with unit and integration tests).
