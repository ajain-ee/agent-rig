## Context

The adapter is the only path between the host and an untrusted microVM. The orchestrator uses a small set of operations, and each backend implements them. v1 ships only `sbx`. S2 fixed what comes back from a check run: `exit_code`, `run_state` (`exited`, `timed-out`, `sandbox-died`), `duration` and raw report bytes (`docs/verdict-engine-contract.md`). The S2 engine does not guess, so S3 must report the truth.

**Facts established on `sbx` v0.57.0 (experiment of 2026-12-26, macOS, no repo files touched):**

| Fact | Evidence |
|---|---|
| Exit codes are ambiguous | Inner `exit 125` returns 125, same as "sandbox not found". Inner `exit 127` equals "command not found". `sbx stop` mid-exec returns 143, same as an inner SIGTERM. |
| `state` cannot separate a crash from an idle stop | Both show `stopped`. `exec` on a stopped VM **silently restarts it**. |
| Kernel `boot_id` changes on restart | `/proc/sys/kernel/random/boot_id` changed after stop and start; `/proc/uptime` reset. |
| Killing the host `sbx exec` client leaves the work running in the VM | A loop kept writing after the client got SIGTERM. |
| `timeout` exists in the VM | GNU coreutils 9.7. Kills the whole child tree, exit 124. `-k` kills TERM-ignorers (exit 137). An inner `exit 124` is indistinguishable by code. |
| Directory copy-out recreates the VM's symlinks on the host | `evil.xml -> /tmp/s3-exp/host-secret.txt` appeared on the host. A 50 MB file copied with no cap. |
| Single-file copy-out refuses a symlink | `sbx cp` exits 1, "not found". Regular files copy. |
| Copy-in is safe | Symlinks arrive as dangling links. No host file content leaks. |
| stdout/stderr are separate and the "sandbox started" notice is on stderr | Confirmed. A missing command's error appears on both streams. |
| Network | Under `deny-all`, `pypi.org` returned 403 and showed in `sbx policy log <name>`. |
| Structured output exists | `sbx diagnose --json` (check ids `authentication`, `global-network-policy`, `binary-version`, `daemon`), `sbx ls --json`, `sbx policy ls --json`, `sbx inspect --format json`. |
| Timing | Create about 4 s with a cached image, 84 s first time (218 MB pull). |

## Goals / Non-Goals

**Goals:**
- One adapter interface the gate, baseline and loop can depend on, with one `sbx` implementation.
- A truthful `run_state` for every check run.
- Nothing from the VM is trusted on the host: file type, size and path are checked on the host.
- No leaked VMs: a crash or Ctrl-C leaves something we can find and remove.
- `harness setup` that tells a developer exactly what is missing.
- Unit tests without `sbx`, and integration tests (including hostile-VM tests) where `sbx` exists.

**Non-Goals:**
- Repo mounting for the writer (`--clone` or bind mount): Spike 2 item 1, decided in S6. S3 creates VMs with no workspace mount.
- The model injector, credential check and model canary (S4).
- Choosing check timeouts (S5, from baseline durations), the gate flow and patch handling (S5).
- OpenShell and k8s adapters, repo-declared capability needs (no policy key exists; S1 is unchanged).
- Defending against a hostile process inside the VM forging `boot_id` or lying about its own output. The verdict relies on host-side comparison, not on trusting VM output.

## Decisions

### D1. Interface: five core operations plus named extras
```
SandboxAdapter (Protocol)
  capabilities() -> frozenset[Capability]
  create(name, *, network_allow=()) -> SandboxHandle
  exec(handle, argv_or_script, *, timeout, kill_grace, stdin=None, env=None) -> ExecResult
  copy_in(handle, host_src, vm_dest)
  copy_out_file(handle, vm_path, host_dir, name, *, max_bytes) -> bytes | None
  destroy(handle)                       # idempotent
  -- extras the harness needs, all supported by sbx --
  state(handle) -> running | stopped | missing
  list_names(prefix) -> list[str]
  policy_log(handle) -> list[PolicyEntry]
  destroy_prefix(prefix) -> list[str]   # orphan cleanup
```
`ExecResult`: `exit_code | None`, `run_state`, `duration`, `stdout`, `stderr`, `truncated`, `reason` (human text for logs). The check layer (S5) maps it to S2's `build_outcome`.

*Alternative:* hold to exactly five operations. Rejected: per-VM network rules, the policy log and orphan cleanup are needed, and pretending otherwise pushes them into ad hoc shell calls. PRD wording is updated.

### D2. `run_state` comes from facts, not exit codes
```
exec(cmd, timeout=L, grace=G):
  1. probe boot_id (separate short exec).  differs from handle's recorded id → sandbox-died, do not run
  2. t0; run  timeout -k G L  sh -c <cmd>  via `sbx exec`
  3. t1; probe boot_id again
  4. decide:
       probe failed or boot_id changed        → sandbox-died
       rc in {124, 137} and (t1-t0) >= L      → timed-out
       else                                   → exited  (raw rc)
```
- The first probe happens right after `create` and the id is stored on the handle.
- A probe is `cat /proc/sys/kernel/random/boot_id`. If it fails (non-zero or error), the VM is not trustworthy, so `sandbox-died`.
- The elapsed time is measured around the whole `sbx exec` call, so it is always at least the in-VM elapsed time; `>= L` is therefore a sound test when `timeout` fired.
- `timeout` returns 124 when TERM stopped the command and 137 when `-k` had to KILL it.
- **Accepted ambiguity:** an inner command that exits 124 or 137 at or after the limit is labelled `timed-out`. It was over the limit anyway and the check is red either way.
- `boot_id` guards against honest infrastructure failure. A root process in the VM could fake it, but it could equally forge everything else it writes; the verdict never trusts a VM's word (S2, S5).

*Alternatives:* (a) trust the exit code, rejected by the experiment; (b) `sbx inspect` state, rejected because a crash and an idle stop look the same and `exec` restarts a dead VM silently; (c) a sentinel written by an in-VM wrapper, rejected because the VM is untrusted.

### D3. Timeout is enforced inside the VM
Every check runs under `timeout -k <G> <L>`. Killing the host client is never the timeout mechanism, because it leaves work running. A hard host deadline of `L + G + slack` is a backstop: if the client has not returned, the adapter kills the client and runs `sbx stop <name>` (which ends all processes, confirmed by the `sbx stop` mid-exec run), then reports `timed-out`.

### D4. Output reading
Run `sbx exec` with `subprocess` and separate pipes, read concurrently, cap each stream (default 8 MiB), keep draining past the cap so the child cannot block, and set `truncated`. The "sandbox started" notice stays on stderr, so stdout stays clean for JSON.

### D5. Copy-out: named files only, verified on the host
- Copy out **one named file at a time**, never a directory. Directory copy recreates VM symlinks on the host.
- Destination is a fresh empty `0700` directory made with `safefs`. Names must be plain file names (no `/`, no `..`), the same rule S1 applies to `junit` and `coverage`.
- After the copy: `lstat`; must be a regular file (not a symlink, not a directory), size at most `max_bytes`; otherwise delete and report absent with a reason. Bytes are read only after these checks, using no-follow open.
- A file missing in the VM is `None` (S2 treats a missing report as infra).
- **Tool limit:** `sbx cp` has no size cap, so a hostile VM can still land a large file on the host before the check. We check size inside the VM first (`stat`, advisory only), and the real bound is the VM disk. Documented, not hidden.
- Copy-in uses `sbx cp` directly. The experiment showed host symlinks arrive dangling and nothing leaks. S5 still builds a clean checkout.

### D6. Naming, lifecycle and orphan cleanup
- `create` first checks the name is free and never removes a VM it did not create (found while writing the integration tests: cleanup after a failed create would otherwise delete a pre-existing VM with that name).
- Name: `harness-<run id>-<role>[-<n>]` (e.g. `harness-20261226T063000Z-ab12cd34-verifier-1`), within `sbx`'s 63-character limit.
- Write-ahead: the name is logged to `run.jsonl` (`sandbox.creating`) **before** `sbx create`, then `sandbox.created`, `sandbox.destroyed`. A crash between create and log cannot hide a VM.
- A context manager destroys on exit and on error. The CLI converts SIGINT and SIGTERM to an exception so `finally` runs. Destroy is idempotent: "not found" is success.
- `destroy_prefix("harness-")` lists via `sbx ls --json` and removes matches. `harness setup` warns about leftover `harness-*` VMs with the command to remove them.

### D7. Capabilities
Capabilities are an enum. The `sbx` adapter declares `own-kernel`, `docker-inside`, `egress-allowlist`, `per-sandbox-network`. It does **not** declare `subscription-credential-injection` (the PRD finding for v0.57.0). The harness has a fixed required set (`own-kernel`, `egress-allowlist`, `per-sandbox-network`). `require(adapter, needed)` raises `CapabilityError` listing the missing names, which the caller maps to `ESCALATE(infra)`.
- Declarations are static, tied to the tested version (0.57.0). A newer `sbx` produces a setup warning "untested version" and not a failure.
- Each declared capability has an integration test that proves it (egress deny returns 403; per-sandbox allow works; separate boot_id).
- Repo-declared needs (e.g. "Docker inside") would need a new policy key in S1 and are deliberately out of scope.

### D8. Per-sandbox network rules
`create(..., network_allow=[...])` runs `sbx policy allow network --sandbox <name> <resource>` after creating the VM and before any exec. Global `deny-all` stays. **Verified (task 1.2, 2026-12-26):**
- A sandbox-scoped rule is accepted right after `create`, before the first exec; `pypi.org` then returned 200 for that VM and 403 for a second VM.
- `localhost:<port>` is accepted as a resource (S4's single injector rule).
- `sbx policy log <name> --json` returns `{"allowed": [...], "blocked": [...]}`; entries carry `host`, `rule`, `reason`, `count`, `first_seen`, `last_seen`. The adapter parses JSON, not the table.
- `sbx create --name harness-<25-char run id>-verifier-1` (44 chars) works and leaves `host_mounts` and `runtime_mounts` empty (task 1.3).
- `sbx rm --force <missing>` exits 1 with "sandbox '<name>' not found", as do `inspect` and `stop`. Destroy treats that as success. `sbx ls --json` is a bare list of `{name, status, ...}`; `status` is `running` or `stopped`.

### D9. `harness setup`
Checks, each with `pass | fail | warn`, a message and a fix hint:
1. `sbx` on PATH and a version (warn if different from the tested version).
2. `sbx diagnose --json`: `daemon`, `virtualization`, `authentication` (login) must pass.
3. `global-network-policy` passes and `sbx policy ls --json` contains an active global network rule with id `default-deny-all` and decision `deny` (verified shape).
4. A smoke test: create a throwaway VM, run `true` through the adapter, check `boot_id` stability, destroy.
5. Warn on leftover `harness-*` VMs.

Output is a plain table with exit code 0 (all pass) or 1. Checks are a list of small functions so S4 can register the credential check and model canary. **The model canary and credential check are not in S3** (see Open Questions).

### D10. Test seam
All `sbx` calls go through a `Runner` (every call also passes the global `--no-input` flag so `sbx` never prompts) (`run(argv, input, timeout) -> (rc, stdout, stderr)`). Unit tests use a scripted fake runner (exit 125 collision, 137, 143, stderr notice, boot_id change, hung client). Integration tests are marked `sbx` and run only when `sbx` is installed **and** `HARNESS_SBX_TESTS=1`. They include the hostile-VM cases: planted symlink pointing at a host canary, oversized file, `exit 125`, `exit 124`, kill mid-exec, `sbx stop` mid-exec, restart between runs, refusal to reuse an existing VM name. Failed-create cleanup is covered by the fake-runner unit tests.

### D11. Package layout
`src/harness/sandbox/` with `base.py` (protocol, types, capabilities, errors), `sbx.py` (implementation, runner), `transfer.py` (host-side verification), `setup.py` (checks). `cli.py` gains a `setup` subcommand. New event names are added to `runstore.EVENTS`.

## Risks / Trade-offs

- **`boot_id` read costs two extra execs per check run (about 0.2 s each)** → accepted. Correctness over speed; checks run for seconds to minutes.
- **A hostile VM can land a large file on the host before the size check** → bounded by VM disk; cap checked in the VM first; documented as a tool limit.
- **Static capability table can go stale with a new `sbx`** → version-gated warning plus integration tests that prove each capability.
- **`sbx` is v0.57.0 and young; CLI output or behaviour may change** → structured output where it exists (`diagnose --json`, `ls --json`); a version warning; fixtures pinned in unit tests.
- **Real daemon crash and host out-of-memory kill were not tested** → treated as `sandbox-died` through the probe-failure rule; listed as untested, not claimed as covered.
- **Inner exit 124 or 137 after the limit is labelled `timed-out`** → accepted (D2); the verdict is red either way.
- **Orphan VMs after a hard host crash (`kill -9`)** → write-ahead log plus prefix cleanup and a setup warning; cannot be prevented, can be found.

## Open Questions

- **Confirm:** model canary and credential check move to S4 (assumed here). S3 ships the extensible `setup` framework and the `sbx` checks only.
- **Confirm:** repo-declared capability needs stay out of S3 (assumed). Revisit when a repo needs "Docker inside" declared.
- Where do integration tests run (local only, or a CI runner with `sbx`)? S3 makes them opt-in by environment variable and does not decide CI.
