## 1. Spike 1: dependency install in a deny-all VM (done 2026-12-28; results in `design.md`)

- [x] 1.1 Image contents: Python 3.14.11, uv 0.14.0, git, curl, `timeout`; no node or npm
- [x] 1.2 Window: `uv sync --frozen` on a small fixture took 3 s with only `pypi.org` and `files.pythonhosted.org` allowed; no interpreter download
- [x] 1.3 Revocation: new connections blocked within 1 s; an open connection survives; restart kills it (about 2 s, disk and closed network persist)
- [x] 1.4 Checks after the window: `uv run pytest -q` passes offline with no `UV_*` variables
- [x] 1.5 Candidate over base: `sbx cp` merges (deleted files survive); files keep the host uid (needs a root chown); editable install picks up a new module
- [x] 1.6 Template: snapshot about 1 s, create from it 4 s, venv present, network closed, pytest passes offline
- [x] 1.7 Record findings in `design.md`; D2 changed to revoke plus restart, D13 added
- [x] 1.8 Real repo (Gatehouse, on a `git archive` copy): plain install fails on private ssh deps; vendored-wheel recipe works (15 s); `uv run` re-syncs offline (use `--no-sync`); `postgres:16` pre-pulled in the window survives restart; full integration suite passes closed (4m45s). Route A chosen for this change (D3, D7, D14)

**Follow-up, not part of this change:** Before Route B (not this change): find out why the snapshot of a VM that ran the suite took 278 s, and whether Ryuk's image is required

## 2. Adapter: removable network rules (sandbox-adapter spec; design D2)

- [x] 2.1 Add `allow_network`, `revoke_network` (pass `--force`; idempotent) and `restart` (stop, boot, return a new handle with the new boot id) and `reachable` to the protocol and the `sbx` adapter; log `sandbox.network_revoked` and `sandbox.restarted`; add the events to `runstore.EVENTS`
- [x] 2.2 Add the in-VM closed-network probe helper (fail-closed result)
- [x] 2.3 Unit tests with the fake runner: allow after create, revoke twice, revoke of a missing rule, global rule untouched, restart re-records the boot id, an unannounced boot id change is still `sandbox-died`
- [x] 2.5 Add an ownership helper: `chown -R agent:agent <dir>` through an exec as root, with a test against the fake runner
- [x] 2.4 Integration test (env-gated, as S3): rule removed blocks a new connection; a connection opened before the revoke is gone after `restart`; files and the closed network persist across `restart`

## 3. Policy: `install` key and inference (policy-loading, check-inference specs; design D5)

- [x] 3.1 Add `install` to the policy schema, type checks and the `Policy` object; act on `install`, `network.registries`, `protected` and `generated`
- [x] 3.2 Add the inferred install row (`pyproject.toml` with a regular-file `uv.lock` under `root` gives `uv sync --frozen`), read from the base commit, labelled INFERRED; change the inferred pytest check to `uv run --no-sync pytest -q` whenever an install is inferred (the existing S1 check and its tests change)
- [x] 3.6 Add the `root` key (default `.`) to the schema and `Policy`; read the lockfile and manifests under it; unit tests for a nested project (Gatehouse shape)
- [x] 3.7 Accept several Docker Hub hosts in `network.registries` and keep the list in the policy hash and the cache key
- [x] 3.3 Include the install command in the baseline cache key input (not in the policy hash)
- [x] 3.4 Unit tests: declared, wrong type, absent, pyproject without lockfile, working-tree-only lockfile
- [x] 3.5 Update `docs/policy-and-run-store-contract.md`

## 4. Patch intake (patch-intake spec; design D11, D12; resolved questions 2, 3, 5, 6)

- [x] 4.1 Implement the chosen mechanism (design, resolved 2 and 3): temporary-index apply, `git diff-tree --raw` inspection, `git archive` of the resulting tree, tree SHA logged; `may_change` globs match test IDs and repo-relative paths
- [x] 4.2 Implement patch validation: symlinks, submodules, paths outside the repo, unopted executable-bit changes; each rejection has a reason
- [x] 4.3 Implement the extraction command (stage untracked, `--binary`) as a function the writer story can call
- [x] 4.4 Implement protected-path restore (default list plus `vendor/`, policy `protected`, delete candidate-only files, `may_change` opt-out) and the restored-paths record; test that a patch replacing `vendor/x.whl` is restored
- [x] 4.5 Implement the gitleaks scan (description without value); a missing binary gives a non-blocking `secret-scan-unavailable` finding and a `harness setup` warning
- [x] 4.9 Add the non-blocking `build-config-changed` finding when `pyproject.toml` changes
- [x] 4.6 Implement diff size excluding lockfiles and `generated`
- [x] 4.7 Store `patch.diff` and the restore record through `safefs`
- [x] 4.8 Unit tests with hostile fixtures: symlink to a host canary, `..` path, submodule, exec bit, untracked file included, protected file edited and added, `--may-change` opt-in, large lockfile diff, secret in diff

## 5. Prepare and install (dependency-install spec; design D1 to D3, D6, D7)

- [x] 5.1 Implement `prepare(vm, tree)`: copy the full tree into an empty directory, fix ownership as root, allow, install, then (in `finally`) revoke and restart, probe closed, then return
- [x] 5.2 Enforce the ordering: nothing marked hidden is copied before the probe passes
- [x] 5.3 Implement the lockfile comparison and the `lockfile-changed` finding (lockfile read under `root`)
- [x] 5.6 Run `install` and the checks from `root`; copy the whole repo into the VM (D15); on an install failure, attach the blocked hosts from `policy_log` to the failure reason
- [x] 5.4 Implement the install failure mapping (baseline, gate unchanged, gate changed) and build the red `GateResult` in the gate without calling `judge` (design, resolved 1)
- [x] 5.5 Unit tests (fake adapter): order of calls, revoke and restart on failure, probe failure gives infra, no install command skips the window, failure mapping rows, no overlay onto an existing tree (a deleted file does not survive)

## 6. Baseline (baseline-cache spec; design D8, D9)

- [x] 6.1 Implement the cache key, atomic store and corrupt-entry handling through `safefs`
- [x] 6.2 Implement the baseline run: fresh VM, prepare on the base tree, run checks, copy out reports, `build_outcome`, record durations
- [x] 6.3 Refuse to cache infra baselines (judged by S2, failed install, dead VM)
- [x] 6.4 Copy the entry to the run folder as `baseline.json`
- [x] 6.5 Implement the timeout chooser from baseline durations with its constants in one place
- [x] 6.6 Unit tests: hit, miss on each key part, corrupt entry, symlinked path, infra not cached, durations present, timeout clamp

## 7. Gate (gate-run spec; design D10)

- [x] 7.1 Implement a gate run: fresh VM named by role and index, copy in the candidate, prepare, run every check with its timeout, copy out only declared reports, `build_outcome`
- [x] 7.2 Implement the flake re-run: `plan_reruns`, a second fresh VM for exactly those checks, `judge`
- [x] 7.3 Wire `run_subset` for checks that declare it, leave rule 4 unwired in this change and report "old-tests check skipped" (design, resolved 4)
- [x] 7.4 Destroy VMs on success, error and interrupt; capability check up front
- [x] 7.5 Add `gate.started`, `gate.check`, `gate.ended` events to `runstore.EVENTS`; bounded excerpts only
- [x] 7.6 Unit tests (fake adapter): evidence only from named files, absent report is infra, timeout is red, flaky finding, no re-run VM when none planned, VM destroyed on error, capability missing
- [x] 7.7 Expose the gate as library functions only (design, resolved 7); the env-gated integration test is the driver

## 8. End-to-end verification

- [x] 8.1 Build a small public-dependency fixture repo with a passing and a failing test, a protected-file edit case, a lockfile-change case and a hostile patch
- [x] 8.4 Gatehouse-shaped checks on a `git archive` copy (never the working checkout): declared `install` with vendored wheels and `docker pull postgres:16`, unit check via `.venv/bin/pytest`, integration check closed; a patch that replaces a vendored wheel is restored
- [x] 8.2 Env-gated integration test: baseline, then a good patch is green, a patch that breaks a test is red, a flaky test is flagged, a hostile patch is rejected, VMs are all removed (the last fixture fails on leftover `harness-itest-*` VMs, as in S3)
- [x] 8.3 Check that no check ran while the registries were reachable (policy log shows registry hosts only during the install window)

## 9. Docs

- [x] 9.1 Write `docs/gate-contract.md` (`GateResult`, `prepare`, baseline cache layout, what S6 and S7 may rely on, known limits)
- [x] 9.2 Update `docs/stories.md` (S5 bullets, install phase, templates deferred) and PRD §7 step 11 and §12 (lockfile and install handling, window ordering)
- [x] 9.3 Update `docs/sandbox-adapter-contract.md` (new operations, the item "dependency installs in a deny-all VM" is now decided)
