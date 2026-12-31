# Sandbox adapter contract (from change `s3-sandbox-adapter`)

What later stories can rely on. Code: `src/harness/sandbox/`. Tested against `sbx` v0.57.0.

## Using it
```python
adapter = SbxAdapter(on_event=run.log)            # on_event writes run.jsonl
require(adapter)                                   # CapabilityError -> ESCALATE(infra)
with sandbox_session(adapter, sandbox_name(run.run_id, "verifier", 1),
                     network_allow=["pypi.org"]) as vm:
    adapter.copy_in(vm, host_path, "/work/patch.diff")
    r = adapter.exec(vm, ["sh", "-c", check.run], timeout=900, kill_grace=10, workdir="/work")
    report = adapter.copy_out_file(vm, "/work/out", "junit.xml", scratch=scratch, max_bytes=5_000_000)
# destroyed on exit, on error, and on Ctrl-C / SIGTERM (wrap main in terminate_as_exception())
```
`cli.main` already wraps `run` and `setup` in `terminate_as_exception()`.

## `exec` result (feeds S2 `build_outcome`)
`ExecResult(exit_code, run_state, duration, stdout, stderr, truncated, reason)`. `run_state` is S2's `RunState`.

| `run_state` | Meaning | How the adapter knows |
|---|---|---|
| `exited` | Command finished, VM is the same VM | Boot id unchanged before and after. `exit_code` is the raw code, including 125, 127, 137, 143. |
| `timed-out` | Over the limit | Exit code 124 or 137 **and** measured time at least the limit; or the host deadline (limit + grace + 10 s) was hit, in which case the VM is stopped. |
| `sandbox-died` | VM restarted, was removed, or cannot be asked | Boot id changed or unreadable before or after. The command is **not run** if the boot id changed beforehand. `exit_code` is None. |

- After `sandbox-died` or the host-deadline backstop, the VM is unusable: later execs report `sandbox-died`. The caller destroys it.
- A command that itself exits 124 or 137 after the limit is labelled `timed-out`. It was over the limit anyway; the check is red either way.
- `stdout` and `stderr` are bytes (untrusted), each capped at 8 MiB (`truncated` says so). `stdout_text` decodes with replacement.
- **Choosing `timeout` is S5's job.** The adapter only enforces it, inside the VM, for the whole process tree.
- Commands are argv lists. For a shell string use `["sh", "-c", cmd]`.

## Network window, restart, ownership (added by S5)
- `allow_network(vm, resources)` and `revoke_network(vm, resources)` (`sbx policy allow|rm network --sandbox`, with `--force`; an absent rule is success; logs `sandbox.network_revoked`). Removing a rule blocks **new** connections within about a second but **does not close open ones**.
- `restart(vm) -> new handle`: stop, boot, new boot id (logs `sandbox.restarted`). About 2 s; the disk, installed files, pulled Docker images and the removed rules persist; every process and connection is gone. Use the **returned** handle: the old one reports `sandbox-died`, and any other boot id change still does.
- `reachable(vm, host) -> bool`: an in-VM HTTPS probe; raises if the VM cannot be asked, so silence is never read as "closed".
- `chown_tree(vm, path)`: `chown -R agent:agent` as root. `sbx cp` keeps the host numeric uid, so a copied tree is not writable by the exec user until this runs.
- `tool_version()`: the `sbx` version line (baseline cache key).
- `sbx cp <dir> vm:<dest>` **merges** into an existing destination, so a file deleted in the candidate would survive. S5's `prepare` refuses a destination that exists.
- `reattach(handle) -> handle` (change `writer-vm-idle-restart`): reads the current boot id. Same id: the same handle. New id (the VM idled, auto-stopped, and the next `exec` started it): a handle with the new id, and `sandbox.reattached` is logged. Raises `SandboxError` if the VM is gone or the id is unreadable. It does not relax `exec`: the old handle still reports `sandbox-died`. The caller must re-prove the network state first (see `ensure_ready` in `docs/writer-loop-contract.md`).
- Dependency installs in a deny-all VM are decided: see `docs/gate-contract.md` (window, install, revoke, restart, probe).

## Files
- `copy_out_file(vm, vm_dir, name, *, scratch, max_bytes) -> FileResult(data | None, reason)`. `None` with `reason` `"absent"` is a missing file (S2: missing report is infra). Other reasons (symlink, not a regular file, over the cap) are refusals. `CopyError` means the copy itself failed (carries the `sbx` exit code).
- `name` must be a plain file name; `vm_dir` an absolute path without `..`. Violations raise `UnsafeFileError` before any call.
- Directories are never copied out. (Experiment: `sbx cp` of a directory recreates the VM's symlinks on the host.)
- `scratch` is a host directory the adapter makes a fresh `0700` subdirectory in, and removes. Nothing is left behind.
- `copy_in(vm, absolute_host_path, absolute_vm_path)`. Host symlinks arrive as dangling links; no host content leaks.
- S5 still builds the clean checkout it copies in.

## VM lifecycle
- Name: `sandbox_name(run_id, role, n)` -> `harness-<run id>-<role>[-<n>]`, at most 63 characters.
- `create` refuses a name that already exists and never removes a VM it did not create. It creates a VM with **no workspace mount** (`sbx create --name N shell`, or `claude` for writer VMs: `create(..., agent="claude")`; any other value is refused before `sbx` is called, because `sbx create` also accepts kit references), reads the boot id, and applies `network_allow` (per-VM `sbx policy allow network --sandbox N <resource>`; `localhost:<port>` is accepted) before any exec.
- Events in `run.jsonl`: `sandbox.creating` (before `sbx create`), `sandbox.created`, `sandbox.destroyed` (`already_gone` true or false), `sandbox.destroy_failed`.
- `destroy` is idempotent ("not found" is success). `destroy_prefix("harness-")` removes leftovers; `list_names(prefix)` finds them.
- `policy_log(vm)` returns `PolicyEntry` rows (host, allowed, rule, reason, count, times) from `sbx policy log <vm> --json`. S7 uses it for the network section.

## Capabilities
`sbx` declares own-kernel, docker-inside, egress-allowlist, per-sandbox-network. It does **not** declare subscription-credential-injection (so S4's host injector is required). `HARNESS_REQUIRED` is own-kernel, egress-allowlist, per-sandbox-network. Repo-declared needs (for example "Docker inside") have no policy key yet; adding one is a separate change to S1.

## `harness setup` (extensible)
Checks are registered with `@register(name, requires=(...))` in `harness.sandbox.setup`. A check whose requirement failed or was skipped is skipped. S4 registered the `credential` and `model-canary` checks here (see `docs/model-injector-contract.md`). Exit code is 1 if any check fails; warnings do not fail it.

## Known limits and untested items
- **`sbx cp` has no size cap.** The adapter checks the size inside the VM first (advisory: a hostile VM can lie), then on the host after copying and deletes oversize files. A hostile VM can still land a large file on the host before that check; the VM's disk size is the real bound.
- `boot_id` detects honest infrastructure failure. A root process inside the VM could fake it; it could equally forge everything else it writes, so the verdict never trusts VM output (S2, S5).
- Not tested: a real daemon crash, a host out-of-memory kill, a hostile process faking `boot_id`.
- Not decided here: the writer's repo mount (`sbx create --clone`, Spike 2 item 1, S6) and dependency installs in a deny-all VM (item 4): decided in S5, see above.
- `sbx` is young (v0.57.0). `harness setup` warns on any other version. Integration tests: `HARNESS_SBX_TESTS=1 uv run pytest tests/test_sbx_integration.py` (about 2 minutes, creates and removes VMs; the last fixture fails if any `harness-itest-*` VM is left).
