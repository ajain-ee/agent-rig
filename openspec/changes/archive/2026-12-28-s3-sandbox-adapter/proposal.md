## Why

Every VM-based step (baseline, gate, writer) reaches the sandbox through one adapter, and that adapter is the only place where output from an untrusted VM enters the host. S2 already fixed what the verdict engine needs back (`exit_code`, `run_state`, `duration`, raw report bytes) and said "the engine does not guess". A 2026-12-26 experiment on `sbx` v0.57.0 showed the naive adapter would guess wrong: exit codes cannot tell a failed test from a failed sandbox, killing the host client leaves work running in the VM, and copying a directory out recreates the VM's symlinks on the host. S3 must get these right before S5 and S6 build on it.

## What Changes

- Add a sandbox adapter interface with the core operations (create, exec, copy in, copy out, destroy) plus the small extras `sbx` supports and the harness needs: `state`, `policy_log`, and destroy-by-prefix for orphan cleanup. Add one `sbx` implementation over the CLI.
- Add capability declaration and a check that names the missing capability and ends the run `ESCALATE(infra)`.
- Run every check inside the VM under `timeout -k` so a timeout kills the whole process tree (killing the host `sbx exec` client does not).
- Decide `run_state` from facts, not exit codes: the adapter's own deadline gives `timed-out`; a changed kernel `boot_id` (read before and after every exec) gives `sandbox-died`; otherwise `exited` with the raw code. Never exec on a VM that restarted silently.
- Read stdout and stderr separately and cap their size.
- Copy out one named file at a time (never a directory) into a fresh empty `0700` host directory, then verify it is a regular file under a size cap. Copy-in uses `sbx cp`, and symlinks arrive as dangling links.
- Name every VM `harness-<run id>-<role>`, log the name to `run.jsonl` before creating it, and make destroy idempotent and run on error and interrupt.
- Add `harness setup`: checks `sbx` install and version, login, `deny-all` global policy, and a create/exec/destroy smoke test. It reports each check with a fix hint and exits non-zero on failure.
- Update `docs/stories.md` and PRD wording ("five operations" becomes the core five plus named extras; model canary moves to S4).
- Add a fake-`sbx` unit-test seam and a marked integration suite that runs only where `sbx` is installed, including hostile-VM tests.

**Assumptions to confirm (decided here, easy to reverse):**
1. The model canary calls move from S3 to S4, because a canary that proves anything needs the injector. `harness setup` is built so S4 adds the credential check and canary.
2. Repo-declared capability needs (e.g. "Docker inside") are out of scope, because S1's policy has no such key. The capability check uses a harness-wide required set (own kernel, egress allowlist, per-sandbox network rules).

## Capabilities

### New Capabilities
- `sandbox-adapter`: The adapter interface and `sbx` implementation: lifecycle, naming, orphan cleanup, capability declaration and check, network rules at create, state and policy log.
- `check-execution`: Running a command in a VM and reporting `exit_code`, `run_state`, `duration` and separate stdout and stderr, including in-VM timeout and restart detection.
- `sandbox-file-transfer`: Safe copy in and copy out between host and VM, with symlink, type and size checks on the host.
- `harness-setup`: The `harness setup` command and its checks.

### Modified Capabilities
<!-- None. S2's verdict specs are unchanged: S3 conforms to the existing run_state contract. -->

## Impact

- New code under `src/harness/sandbox/` and a `setup` command in `cli.py`; new tests with a fake-`sbx` runner and an `sbx`-marked integration suite.
- New `run.jsonl` events for sandbox lifecycle (added to `runstore.EVENTS`).
- S5 (gate) consumes the adapter and chooses per-check timeouts. S4 (injector) adds the credential check and model canary to `harness setup`. S6 uses `state` and `run_state` for the "unexpected stop is an infrastructure failure" rule. S7 reads `policy_log` for the network section.
- Depends on `sbx` on the host. Tested facts are in `design.md`. Untested: real daemon crashes, a hostile process faking `boot_id`, and the writer's `--clone` mount (S6).
- No change to S1 or S2 contracts.
