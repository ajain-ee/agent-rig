## Context

S5 turns a candidate patch into evidence and compares it with the base commit. The inputs already exist: S1 (policy, run store, `safefs`), S2 (`build_outcome`, `plan_reruns`, `judge`, all pure) and S3 (`SbxAdapter`: create, exec, `copy_in`, `copy_out_file`, destroy, network rules at create). What is missing is everything between them: the candidate tree, installing dependencies in a VM with no network, the baseline and its cache, and the host-side handling of an untrusted patch.

```
 host (trusted)                                      verifier VM (untrusted, deny-all)
 ──────────────────────────────────────────          ─────────────────────────────────
 patch.diff ─► intake (validate, restore protected,
               gitleaks, diff size)  ─► candidate files
                                           │ copy_in
 prepare(vm) ──────────────────────────────┼─► [window open: registries only]
                                           │     install            (uv sync --frozen)
                                           │   [window closed: revoke + restart, verified]
                                           │   (hidden checks would be copied in here)
 run each check (S3 exec, timeout) ◄───────┼─► checks write $HARNESS_OUT/*.xml
 build_outcome ◄── copy_out_file (named) ──┘
 plan_reruns ─► fresh VM ─► judge ─► GateResult
```

**Facts established on `sbx` v0.57.0** (help text, then Spike 1 on 2026-12-28, macOS, Apple silicon; the script and raw log lived in `/tmp/spike1/` and are not kept in the repo):

| Fact | Source |
|---|---|
| The `shell` image is Debian aarch64 with Python 3.14.11, uv 0.14.0, git, curl and `timeout`; no node or npm | Spike 1 |
| A per-sandbox rule can be removed from a running VM: `sbx policy rm network --force --sandbox N --resource H` (without `--force` it asks y/N) | Spike 1 |
| After removal a **new** connection is blocked within 1 s (403). An **already-open connection keeps working**: a keep-alive client kept getting 200 for at least 28 s after the removal | Spike 1 |
| `sbx stop` then any exec restarts the VM in about 2 s in total. The boot id changes; the disk (including `.venv`) and the closed network persist; processes started through exec are gone and the keep-alive connection did not survive | Spike 1 |
| `uv sync --frozen` on a 7-package fixture took 3 s in the window. `uv run pytest -q` then passed with the network closed, with no `UV_*` variables. A module added after install imported (editable install) | Spike 1 |
| `sbx cp` keeps the **host numeric uid**: copied files were owned by 501 and not writable by the exec user `agent` (uid 1000). `sudo -n` works for `agent`, and `sbx exec -u root` works | Spike 1, `sbx cp --help` |
| `sbx cp <dir> vm:<dest>` **merges** into an existing destination: a file deleted in the candidate stayed in the VM | Spike 1 |
| `sbx template save` asks to stop a running VM, then snapshots in about 1 s. The fixture template was about 240 MB against a 218 MB base image; creating a VM from it with `-t` took 4 s; the venv was present, the network closed, and pytest passed offline | Spike 1 |
| During a successful install the policy log also showed a few **blocked** `pypi.org:443` entries (proxy type `forward`) beside the allowed ones; unexplained and harmless so far | Spike 1 |
| `sbx` warns that a connection to any hostname that resolves to an allowed address may succeed, and that connections it does not decrypt are not host-checked | `sbx policy --help` |
| The Gatehouse spike installed from PyPI plus vendored wheels in a second sandbox: 588 unit tests in 21 s, about a minute of install and boot; a lockfile with private git repositories did not install | PRD §13 |

**Spike 1b/1c: a real repo (Gatehouse `backend/`, copied with `git archive HEAD` into `/tmp`; the checkout itself was never written):**

| Fact | Source |
|---|---|
| Plain `uv sync --frozen` **fails in 1 s**: the lockfile has two private `ssh://git@github.com/...` git dependencies and the VM cannot reach github.com | Spike 1b |
| The repo's own Dockerfile recipe works: `uv sync --frozen --no-install-package <private>…` then `uv pip install --no-deps ./vendor/*.whl` (wheels committed in `backend/vendor/`). 14-15 s, venv 164 MB, private packages import | Spike 1b |
| After the window closed, **`uv run pytest` fails** (it re-resolves the git sources and tries ssh). `uv run --no-sync pytest` and `.venv/bin/pytest` work: 776 unit tests passed in about 22-25 s and a JUnit file was written | Spike 1b |
| Docker runs inside the VM. `docker pull postgres:16` and `testcontainers/ryuk:0.8.1` in the window took about 58 s and needed **four** hosts: `registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com`, `production.cloudfront.docker.com` (the first pull failed on the fourth; the policy log named it) | Spike 1c |
| The pulled images **survive the restart**, the daemon comes back, and a container starts with no network (`docker run --pull never`) | Spike 1c |
| The full Gatehouse integration suite passed with the network closed: **1439 passed, 2 skipped in 4m45s** (whole repo copied in; the first run copied only `backend/` and a test failed on `deploy/db-roles.sql`) | Spike 1c |
| `sbx template save` of the VM that ran the suite took 278 s (2m27s in the snapshot step), against 1-18 s earlier; cause unknown | Spike 1c |
| `sbx template save` and `sbx template rm` both need a stopped VM / `--force`; they prompt otherwise | Spike 1 |

The first fixture was tiny; its 3 s install said little. Gatehouse (about 95 locked packages) installs in 15 s, but only because the private wheels are vendored.

**Status labels below:** *Decided* means agreed in the exploration discussion. *Proposed* means my recommendation, not yet confirmed. Open questions are at the end.

## Goals / Non-Goals

**Goals:**
- A gate that tests exactly the candidate (base plus validated patch plus restored protected paths) in a fresh VM and feeds only host-verified evidence to S2.
- A baseline that is cached safely and never cached when it is infra.
- A dependency install that cannot leak anything confidential and cannot be poisoned by the writer.
- A seam (`prepare`) that lets a later change swap per-gate installs for a snapshot cache without touching the gate.
- Everything testable without a writer, so the verification half works before S4 and S6.

**Non-Goals:**
- Template or snapshot dependency cache (later change; see D3).
- npm, Go, Maven or other ecosystems (the table gets more rows later).
- Resolving private git or registry dependencies by the harness itself (host-built wheels, a registry proxy). A repo may vendor them (D7); otherwise the install fails cleanly.
- Network access during checks. The checks always run closed; anything they need from the network, including Docker images, is fetched in the install window (D14).
- Hidden checks, the writer VM, the injector, the branch builder.
- Fast gate versus full gate split (S6; the gate here runs every check).

## Decisions

### D1. Install is an explicit phase, not part of the checks (*Proposed*)
The gate runs the policy's `install` command first, then the checks. Reason: `uv run pytest` syncs implicitly, and under a closed network that failure looks like a red test, which would blame the agent. An explicit phase separates "could not install" (infra or agent lockfile) from "tests failed". It also gives the network window a start and an end.

*Alternative:* leave installs inside check commands and open the network for the whole gate. Rejected: agent-written code and tests would run with the registries open, and hidden checks could not be added later without a leak.

### D2. Network window, then restart, then verify (*Decided*, measured in Spike 1)
```
allow_network(vm, registries) → exec install → revoke_network(vm, registries)
   → restart(vm)                        ← kills every process and connection from the window
   → probe a registry host from inside the VM: must FAIL
   → only then: copy hidden files, run checks
```
- Spike 1 showed that removing the rules blocks new connections but **does not close an open connection**. A process started during install could keep talking to an allowed host after the window "closes". Restarting the VM ends all of them: the restart took about 2 s, kept the disk, kept the network closed, and the keep-alive process and connection were gone.
- `restart(handle)` is a new adapter operation: stop, boot, read and record the new boot id, log `sandbox.restarted`. It is the only way a boot id change is expected; any other change is still `sandbox-died` (S3).
- Revoke and restart run in a `finally`, so they happen when install fails too.
- The probe makes the close **fail-closed**: if a registry host is still reachable, `ESCALATE(infra)`. It is a short in-VM command with a small timeout. The VM is untrusted, so this is a health check against honest failure, in the same spirit as `boot_id`.
- Why the window is acceptable: the agent's own code and tests run in the verifier anyway, the VM holds no credentials, and S2 never trusts VM output. The risks the window adds are the hidden-check leak (fixed by ordering and the restart) and cache poisoning (fixed by D3).
- Residual: a package could leave something that runs on every Python start (for example a `.pth` file). That runs during the checks with the network closed, so it can read hidden files but cannot send them anywhere. It is the same exposure as agent test code.

*Alternative considered:* a builder VM with the window, snapshotted, with the gate VM created from the snapshot so it never has a window (Route B in D3). Cleaner in principle, deferred for cost, not for safety.

### D3. Install source and the lockfile-change case (*Decided*)
```
 baseline:  base checkout, base lockfile                    (no window needed beyond install)
 gate:      candidate tree (protected restored), candidate lockfile
            lockfile same as base → still installs (fresh VM) → no finding
            lockfile changed      → installs the new set → finding `lockfile-changed` (non-blocking)
```
The PRD lists a lockfile change as a non-blocking finding and does not protect lockfiles, so an agent that legitimately adds a dependency must be able to pass. Installing the base lockfile would make that task unpassable.

**Templates are left out of the first cut (*Decided* provisionally).** `prepare(vm, tree)` is the seam: today it opens the window, installs, closes it and restarts. Spike 1 measured the alternative and it is cheap: a snapshot took about 1 s, a VM boots from it in 4 s, and the fixture template was only about 20 MB larger than the base image.

| Route | How | Cost |
|---|---|---|
| A (this change) | Every VM installs for itself: window, install, revoke, restart | Install time on every gate and every flake re-run |
| B (follow-up) | A builder VM installs with the window and is snapshotted (keyed by lockfile hash, install command, `sbx` version); gate VMs are created from the snapshot and never have a window | Template naming, cleanup and cache key; the image store grows (about 5 GB used on the test machine, 80% reclaimable) |

B is cleaner on security (no gate VM ever has a window, so no restart is needed) and faster. A is simpler. Measured on Gatehouse: install is 15 s and the image pulls 58 s, against a 25 s unit suite and a 4m45s integration suite, so per-gate installs are not the bottleneck and Route A is acceptable. The caveat for Route B is that a snapshot of a VM that ran a long Docker workload took 278 s (cause unknown), so "templates are cheap" is only shown for small VMs. A template is built only from base content for the baseline, and from the candidate lockfile when it changed; it never contains writer VM state.

### D4. Python and `uv` only in this change (*Decided*)
One `install` command (`uv sync --frozen`), one set of allowed hosts (PyPI and its file host). The image already holds Python 3.14 and uv, so no interpreter download is needed for repos that accept 3.14. A repo that pins an older interpreter (for example `<3.14`) would make `uv` fetch one and need more hosts; that case is untested. Other ecosystems add rows to the inference table later and may need their own window rules (npm `postinstall` scripts run arbitrary code, and the image has no node).

### D5. `install` is a policy key and an inference-table entry (*Proposed*)
- Declared: top-level `install: "<command>"` in `.harness.yaml` (adds one key to S1).
- Inferred: `pyproject.toml` plus a regular-file `uv.lock` at base (under `root`) gives `uv sync --frozen`, labelled INFERRED. **The inferred pytest check becomes `uv run --no-sync pytest -q`** when an install is inferred: after the window is closed, plain `uv run` re-syncs and fails on lockfiles with git sources (Spike 1b). Gatehouse is not inferable (private dependencies); it needs a declared policy. No lockfile gives no install, so a missing dependency shows up as a failing baseline instead of silently installing something.
- The install command is part of the baseline cache key, because inferred policies hash only `id<TAB>command` lines today.

*Alternative:* hard-code `uv sync --frozen` in the gate. Rejected: language knowledge must live in the table (S1 rule), and repos with another command could not declare it.

### D6. Install failure mapping (*Proposed*)
| Where | Lockfile vs base | Result |
|---|---|---|
| Baseline | n/a | `ESCALATE(infra)`, not cached, log tail recorded |
| Gate | same | `ESCALATE(infra)` (the base installed fine, so not the agent) |
| Gate | changed | retryable failure with an install-output excerpt (the agent changed it) |

The third row needs a way to reach `judge`; see Open Questions.

### D7. Private dependencies: vendored wheels work, anything else fails cleanly (*Decided*, measured on Gatehouse)
- The VM cannot reach private git hosts and must not receive credentials. A plain install of a lockfile with ssh git dependencies fails fast (Spike 1b) and, in the baseline, ends `ESCALATE(infra)` with the log tail naming the host.
- A repo that **vendors** its private wheels (Gatehouse: `backend/vendor/*.whl`, built from the lockfile's pinned commits) installs them from local files: declare `install` as the repo's own recipe. No network is needed for them.
- **`vendor/` must be a protected path.** The wheels are code installed in the verifier, and an agent's patch could replace them. They are restored from base before every gate. (`vendor/SHA256SUMS` exists in Gatehouse but nothing checks it; checking it in the install command is the repo's choice.)
- *Later:* host-built wheels (the host reads pinned commits from the lockfile, builds with the user's own access, and copies the wheels in) match the PRD's "resolve on the host" preference but run private build code on the host; a host-side registry proxy is the alternative. Neither is in this change.

### D8. Baseline cache key and storage (*Proposed*)
Key: `(base SHA, policy hash, install command, hidden-checks hash, tool versions)`. The base SHA already fixes the lockfile, so the lockfile hash is not in the key. "Tool versions" is the `sbx` version plus the sandbox image identity when `sbx` exposes it; if it does not, the `sbx` version alone (a known weakness, listed in Risks). Stored as `$HARNESS_HOME/baselines/<key>.json`, written atomically through `safefs`, with a copy as `baseline.json` in each run folder. A corrupt entry is ignored and rebuilt. Never cached: an infra-judged baseline (per S2), a failed install, a dead VM.

### D9. Check timeouts from baseline durations (*Proposed*, numbers tunable)
Gate timeout = `clamp(multiple × baseline duration, floor, ceiling)` with a default when no baseline duration exists. Starting values: multiple 3, floor 60 s, ceiling 1800 s, baseline default 900 s (the S3 docs use 900). These are constants in one place, set from Spike 1 timings.

### D10. Gate flow and flake re-run (*Decided*, per the S2 contract)
`prepare` then every check (all checks, no fail-fast in this change), `build_outcome` per check, `plan_reruns`, a second fresh VM prepared the same way for exactly those checks, `judge`. A fresh VM costs another install, which is the price of a clean re-run; it is the first thing templates would cut.

### D11. Patch intake rules (*Decided* as behaviour; mechanism is an open question)
Reject symlinks, submodule changes, paths outside the repo, executable-bit changes not opted in; extract with `git add -A && git diff --cached --binary` so untracked files are included; run gitleaks; compute diff size excluding lockfiles and `generated`. Rejected patches are `ESCALATE(infra)` with a reason.

### D12. Protected paths: whole-file restore, Python-first (*Proposed*)
Restore the PRD §12 default list plus `protected`, from the base commit, whole file; delete a protected file that only the candidate has; report every restored path; `--may-change` opts a path out and creates a finding. Partial-file protection (`package.json` `scripts`, `pom.xml` plugins) is out of scope with npm and Maven. `pyproject.toml` holds pytest configuration (`addopts`, plugins) but is not in the PRD's default list, since it also holds legitimate dependency changes; S2's disappeared-test rule is the backstop (see Open Questions).

### D13. Copy-in rules for the candidate tree (*Decided*, measured in Spike 1)
- **Whole tree into an empty directory.** `sbx cp` merges, so overlaying the candidate on a prepared tree leaves files the agent deleted. A leftover test would still run and S2's disappeared-test rule would never see it. The gate copies a complete tree into a fresh directory (or clears everything except the environment first).
- **Fix ownership as root after every copy:** `sbx exec -u root <vm> chown -R agent:agent <dir>`. Copied files keep the host uid, which varies by machine, so the adapter or `prepare` normalises it. Without this the install cannot create `.venv`.
- **Keep the environment out of the source tree** if the wipe-and-copy rule is used with a prepared environment: `UV_PROJECT_ENVIRONMENT=/opt/venv` is the candidate, untested.
- **Never copy host `.venv`, `.git` or caches in.** The tree comes from the base commit plus the patch, never from a working directory.

### D14. Pre-pull Docker images in the install window (*Decided*, measured on Gatehouse)
The checks run with the network closed, but some need images (Gatehouse's integration tests start `postgres:16` through testcontainers). The `sbx` VM has its own Docker daemon, so the image is pulled during the window and used afterwards:
```
allow registries + Docker hosts → install (uv sync …; docker pull <image>) → revoke → restart → checks (closed)
```
- Measured: pulls took 58 s, the images survived the restart, a container started offline, and the full integration suite passed (1439 passed in 4m45s).
- `install` is therefore any command (or `sh -c "a && b"`) that needs the network. Declaring which images to pull is the repo's job; the harness does not discover them.
- The Docker Hub hosts are listed in `network.registries` (four were needed; a missing one fails with the host named in the policy log).
- Ryuk (testcontainers' cleanup container) was pulled as well; whether it is required was not isolated. `TESTCONTAINERS_RYUK_DISABLED=true` is the fallback, since the VM is destroyed after each gate.
- Not solved: a check that needs a **new** image the baseline never pulled (for example an agent adds a service) fails closed. That is the safe failure.

### D15. Project root (*Proposed*)
Repos like Gatehouse keep the project in a subdirectory (`backend/`) but need files outside it (`deploy/db-roles.sql`). So the **whole repo** is copied into the VM, and a top-level `root` key (default `.`) sets where `install` and the checks run and where the lockfile and manifests are read. Reports go to the absolute `$HARNESS_OUT`, so they do not depend on the working directory. Protected paths and `generated` stay relative to the repo root. Alternatives: `cd` inside every command (rejected: the harness then cannot find the lockfile for `lockfile-changed` or the cache key); several projects per repo (a later change).

## Risks / Trade-offs

- **An open connection survives revocation** (measured) → restart the VM after install (D2); verified in Spike 1 that this kills it. The probe after restart is a check against honest failure only.
- **Stale project code in the VM** gives a false green, the worst failure here → Spike 1 showed `uv sync` installs the project editable and a module added afterwards imports. The canary stays in the end-to-end test (task 8.2) because other install commands may differ.
- **Ownership and merge surprises on copy-in** (measured: host uid ownership, deleted files survive) → D13 rules and a test for each.
- **Template snapshots of a VM that ran a long workload were slow** (278 s, cause unknown) → Route B stays a follow-up and gets its own measurement; Route A does not depend on it.
- **Vendored wheels are an install-time code path** → `vendor/` is protected (D7).
- **Cold install time makes every gate slow** (and a flake re-run doubles it) → templates are the planned follow-up; the seam is kept; the Spike 1 timing decides.
- **Baseline cache key is too weak** if `sbx` does not expose the image identity → an image change would reuse a stale baseline; mitigated by including the `sbx` version, and by a `--no-cache` escape in the CLI if one is added.
- **gitleaks is not installed** → see Open Questions.
- **Untrusted patch parsing bugs** → prefer inspecting git's own structured output (raw modes and paths) over parsing diff text, and test with hostile fixtures, in the same way S3 did for copy-out.

## Migration Plan

Additive. `harness run` still ends `started` as in S1 until S6 wires the loop, so S5 is reachable through library functions and a test harness, not through a user-visible verdict. Rolling back is removing the new modules and the `install` key. Existing S1 policies stay valid because `install` is optional.

## Resolved with default choices (*Proposed*; overrule any of them)

1. **Install failure after a lockfile change** → the gate builds a red `GateResult` itself (status `red`, feedback with an install-output excerpt, failing key `install:<command id>`) without calling `judge`. S2 stays unchanged. An install failure with an unchanged lockfile is `ESCALATE(infra)` (D6).
2. **Patch mechanism** → keep `patch.diff` as the artifact (the PRD and S7 stay as written), but **validate through git's structured output**: apply it to a temporary index on the host (`GIT_INDEX_FILE`, `git apply --cached`), restore protected paths in that index, inspect `git diff-tree -r --raw` for modes `120000` (symlink) and `160000` (submodule), exec-bit changes and paths outside the repo, then `git archive` the resulting tree into the VM. Record the tree SHA in `run.jsonl`. S7 may later commit that exact tree instead of re-applying the patch; that is an S7 decision, not forced here.
3. **`may_change` for paths** → one list. A glob is matched against test IDs (S2) and against repo-relative paths. The two forms do not collide (`pkg.mod::test_x` against `src/a/b.py`). `--may-change` on the command line works the same way.
4. **`run_subset` `{files}`** → rule 4 stays unwired in the first cut: no inferred check has `run_subset`, and Gatehouse declares none. The gate passes no `subset` to `judge`; the report says "old-tests check skipped". Wiring it needs the "which files are test files" decision, which belongs to a follow-up.
5. **`pyproject.toml`** → not protected (it carries legitimate dependency changes). A change to it adds a non-blocking `build-config-changed` finding, and S2's disappeared-test rule remains the backstop for pytest-config tricks.
6. **gitleaks** → used when installed. If missing, a non-blocking `secret-scan-unavailable` finding is reported and `harness setup` warns. It is not made required in this change.
7. **Driving the gate without a writer** → library functions plus an env-gated integration test (as in S3). No new `harness gate` command now; adding one later is small.
8. **Snapshot time and Ryuk** → stay open, but only matter for Route B (task 1.9).
9. **Fail-fast and tier ordering** → no. Every check runs on every gate in this change.
10. **Where a failed multi-step `install` shows its cause** → the install log tail and the blocked hosts from `policy_log` go into the failure reason and `run.jsonl`. S7 renders them; it only needs the reason string.

## Open Questions

- **Snapshot time (Route B only):** why did the snapshot of the VM that ran the Docker suite take 278 s, and is Ryuk's image required?
- **Host-built wheels** for private dependencies without vendoring: a later change, needs a decision on running private build code on the host.
- **`root` key shape:** accepted as proposed in D15; confirm with a second nested repo when one is available.
