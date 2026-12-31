## Why

S2 can judge evidence and S3 can run a command in a VM, but nothing yet turns "a candidate patch" into evidence: build the candidate tree, install its dependencies in a VM that is otherwise cut off from the network, run the checks, and compare them with the same checks on the base commit. S5 is that step. It is also the first story where a real repo's dependencies must be installed inside a `deny-all` VM, which the PRD leaves open (Spike 2 item 4) and which decides the shape of the gate, the baseline and later the writer VM. Doing S5 before S4 means the whole verification half works, and can be tested, before any agent runs.

## What Changes

- Add an explicit **install phase** before any check runs. It runs a policy-declared or inferred `install` command inside the VM, during a short **network window** that allows only the policy's registries. The window is closed (rules revoked, VM restarted), and the gate verifies it is closed, before any check runs or any confidential file (hidden checks) enters the VM. First cut: Python with `uv` only.
- Add `allow_network`, `revoke_network` (`sbx policy rm network --force --sandbox`) and `restart` to the sandbox adapter. Removing a rule does not close an open connection (measured), so the window is closed by revoking and then restarting the VM.
- Add the `install` policy key (S1): any command that needs the network, so it can also pre-pull Docker images (measured on Gatehouse). Add a `root` key (default `.`) for repos whose project is in a subdirectory; the whole repo is copied in. Infer `uv sync --frozen` when the base has `pyproject.toml` and `uv.lock`, and change the inferred pytest check to `uv run --no-sync pytest -q`, because plain `uv run` re-syncs and fails offline.
- Add the **baseline**: checks run once on the base commit in a fresh VM and cached by `(base SHA, policy hash, install command, hidden-checks hash, tool versions)`. Records pre-existing failures and per-check durations in `baseline.json`. A baseline judged infra is never cached.
- Add the **gate**: a fresh verifier VM from a clean base checkout, the candidate patch applied, protected paths restored, install, checks, copy-out of the declared reports, then S2's `build_outcome`, `plan_reruns` (re-run in another fresh VM) and `judge`. The VM is destroyed after each gate.
- Add **patch intake** on the host: the patch comes from an untrusted VM, so reject symlinks, submodule changes, paths outside the repo and unopted executable-bit changes; restore protected paths; run gitleaks; compute diff size excluding lockfiles and generated files.
- Choose per-check timeouts from baseline durations (S3 only enforces them).
- Copy the candidate as a complete tree into an empty directory and fix file ownership as root (measured: `sbx cp` merges and keeps the host uid).
- Allow a lockfile change by the agent. It gets an incremental install from the candidate lockfile and a non-blocking `lockfile-changed` finding.
- Protect `vendor/` like other protected paths, because vendored wheels are installed in the verifier. A repo that vendors its private wheels installs them from local files (Gatehouse: 15 s).
- Not in this change: templates or snapshots as a dependency cache (a later optimisation behind the same `prepare` step), npm or other ecosystems, harness-resolved private git or registry dependencies (host-built wheels or a proxy; without vendoring they fail cleanly), hidden checks, the writer VM.

**Assumptions to confirm** (reasoned in `design.md`):
1. Python and `uv` only (confirmed).
2. A template-based dependency cache is left out of the first cut (provisional). Spike 1 showed templates are cheap (1 s snapshot, 4 s boot), so this waits only on the install time of a real repo.
3. `install` is both declarable in `.harness.yaml` and inferred, like checks.

## Capabilities

### New Capabilities
- `dependency-install`: The install phase, the network window and its ordering guarantees, install source for baseline and gate, lockfile-change handling and install failure mapping.
- `baseline-cache`: Running, keying, storing and reusing the baseline, and what is never cached.
- `gate-run`: The fresh verifier VM per gate, check execution with timeouts, flake re-run, `run_subset`, evidence handed to S2, and VM cleanup.
- `patch-intake`: Host-side validation and preparation of an untrusted patch: rejects, protected-path restore, secret scan and diff size.

### Modified Capabilities
- `policy-loading`: the loaded policy now also **acts on** `install`, `root`, `network.registries`, `protected` and `generated` (previously only `checks` and `may_change`), and accepts the new `install` and `root` keys.
- `check-inference`: adds an inferred install step for Python projects with a lockfile, and changes the inferred pytest check to `uv run --no-sync pytest -q` (modifies an S1 requirement).
- `sandbox-adapter`: adds removable per-sandbox network rules and a VM restart that keeps the disk and re-records the boot id.

## Impact

- New code: `src/harness/gate/` (prepare/install, baseline, gate run, patch intake, protected paths); `revoke_network` in `src/harness/sandbox/`; `install` in `policy.py` and `inference.py`.
- New `run.jsonl` events for gate, baseline and install (added to `runstore.EVENTS`) and `baseline.json` in the run folder plus a shared baseline cache under `$HARNESS_HOME`.
- S1 contract change: a new policy key and one more inference row. S2 and S3 contracts are used as they are, with one exception under review (how an agent-caused install failure reaches the loop; see `design.md` open questions).
- S6 consumes `GateResult` (status, failing set, feedback, diff size) and the install step for its own writer VM. S7 consumes restored paths, findings and the baseline summary.
- Depends on `sbx` behaviour measured in Spike 1 (rule removal, restart, copy-in ownership and merge semantics) and on `gitleaks` for secret scanning.
- Docs to update: `docs/stories.md`, PRD §7 step 11 and §12 (lockfile handling), and a new contract doc `docs/gate-contract.md`.
