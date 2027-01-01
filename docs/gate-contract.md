# Baseline and gate contract (from changes `s5-baseline-and-gate` and `s11-neutral-verdict-evidence`)

What S6 (loop) and S7 (report, branch) can rely on. Code: `src/harness/gate/`. Tested on `sbx` v0.57.0.

## Using it
```python
cache = BaselineCache(store_root)                       # $HARNESS_HOME or ~/.harness
base  = run_baseline(adapter, repo, run, policy, runnable_checks(policy), cache,
                     tool_versions=adapter.tool_version())      # BaselineInfra -> ESCALATE(infra); BaselineUnstable -> ESCALATE(unstable-check)
g = run_gate(adapter, repo, run, policy, base.outcomes, patch_bytes, n,
             task_may_change=("src/x/**",))              # GateInfra / PatchRejected / CapabilityError -> ESCALATE(infra)
g.result      # S2 GateResult: status, failing_set, feedback, findings
g.intake      # IntakeResult: tree_sha, restored, findings, secrets, diff_size, changes
```
Wrap `main` in `terminate_as_exception()` (S3) so VMs are destroyed on Ctrl-C. `GateRun` also has `lockfile_changed` (path or None), `reran` (check ids re-run in a second VM) and `notes`.

## Flow of one gate
```
capability check -> intake (host, temp git state) -> verifier VM 1: prepare, every check -> destroy
   -> S2 plan_reruns -> verifier VM 2 (fresh): prepare, only those checks -> destroy -> S2 judge
```
`prepare` (per VM): copy the whole tree into an **empty** `/work`, `chown` it, then if `install` is set: allow `network.registries`, run `install` from `root`, **always** revoke, restart the VM, probe that each registry host is unreachable, and only then copy hidden files. Checks run with the network closed and `HARNESS_OUT=/tmp/harness-out`.

## What S6 consumes
- `g.result.status`: `green`, `red`, `escalate-infra`, `escalate-no-checks`, `escalate-unstable` (S2; the loop ends the last as `ESCALATE(unstable-check)`).
- `g.result.failing_set`: compare consecutive sets for `ESCALATE(loop)`. New key `install:failed`: a gate install failed after the agent changed the lockfile.
- `g.result.feedback`: the only text for the teaching message. For `install:failed` the excerpt is the bounded install output tail (and blocked hosts).
- A red install failure does **not** go through `judge`; an install failure with an unchanged lockfile raises `GateInfra` (the base installed fine).
- `g.intake.diff_size`: lines changed, excluding lockfiles and `generated`, for the diff-size limit.
- Names: first VM `harness-<run>-verifier-<n>`, re-run VM `harness-<run>-verifier-rerun-<n>`.

## What S7 consumes
- `g.intake.restored`: protected paths put back from base (reported). `g.intake.findings`: `protected-path-changed` (opted in with `may_change`), `build-config-changed` (`pyproject.toml`), `secret-scan-unavailable`, `secret-scan-failed`. All non-blocking. `lockfile_changed` is the `lockfile-changed` finding.
- `g.intake.tree_sha`: the exact tree that was gated, but it lives in a temporary object directory that is deleted when the gate ends. To build the branch, re-apply the stored patch to base and compare the tree SHA.
- Run folder: `patch-<n>.diff`, `intake-<n>.json`, `baseline.json`. Events: `baseline.started|cached|check|probe|ended`, `gate.started|check|ended`, `sandbox.network_revoked|restarted`.
- The policy log (`adapter.policy_log`) shows registry hosts **allowed** during install and **blocked** afterwards, and also some blocked `…:443 forward` entries even on a good install, and sandbox-internal aliases such as `github.com.<vm>.docker.internal`. Show them without alarm.

## Policy keys S5 acts on
`checks`, `may_change`, `install`, `root`, `network.registries`, `protected`, `generated` (see `docs/policy-and-run-store-contract.md`). `may_change` globs match test IDs (S2) and repo-relative paths. The default protected list is in `gate/paths.py` (`.harness.yaml`, `.claude/`, CI configs, `conftest.py`, `pytest.ini`, `*.pth`, `sitecustomize.py`, `Makefile`, `pom.xml`, `build.gradle`, `vendor/`, …); a protected path in the patch is restored from base unless `may_change` opts it in. A symlink, submodule or executable bit (not opted in) is rejected, even on a protected path.

## Baseline probe (S11)
Round 1 runs every check in a fresh VM. A check with a per-test report runs again in another fresh VM (`harness-<run>-baseline-<round>`) until two consecutive runs agree on every id, status and count, up to its `max_runs`; only those checks go in later rounds. The baseline keeps the stable set, the unstable ids, the per-id counts and the longest duration (`CheckOutcome.tests/unstable/runs/duration`). An exit-code-only check runs once. If a check's unstable share exceeds its `unstable_threshold`, `run_baseline` raises `BaselineUnstable` and writes no cache entry. The probe costs no model tokens; the time is paid once per base commit. Event: `baseline.probe`.

## Reports (S11)
Before each run of a check (baseline probe runs, the gate, the re-run) the same `sh -c` removes the declared reports: `rm -f` for a file name in `$HARNESS_OUT`, `find . -type f -path './<pattern>' -delete` under the project root for patterns (no symlinks followed). A clear that fails exits 125 and is infra. After the run, patterns are expanded in the VM (`find ... -print0`), each file is copied out on its own under the 5 MB per-file cap, at most 1,000 files and 50 MB merged; any refused file, or too many files, makes the check's report an error (infra), never a partial merge.

## Baseline cache
`$HARNESS_HOME/baselines/<sha256>.json`, written atomically through `safefs`. Key: base SHA, policy hash, install command, recipe digest, prelude version, hidden-checks hash (`"none"` for now), `root`, the `sbx` version, the stability settings of every check and a format version (3; older entries are ignored). The sandbox image identity is exposed by `sbx inspect --format json` (`image_digest`) but only for a VM that exists, so it is not in the key: the entry stores it (with the probe outputs, see `docs/recipe-contract.md`) and it is compared with the VM about to use the baseline; a known mismatch rebuilds once, a second ends `ESCALATE(infra)`. A corrupt, wrongly keyed or incomplete entry is ignored and rebuilt. Never cached: a missing or unparseable report, a failed install, a dead VM, a timed-out check (`BaselineInfra`), an unstable check (`BaselineUnstable`). A copy goes to the run folder as `baseline.json`.

## Timeouts
Gate timeout per check: 3 x baseline duration, between 60 s and 1800 s (`gate/checks.py`); 900 s when the baseline has no duration (and for the baseline itself). Install: 1800 s, kill grace 15 s.

## Known limits and untested items
- Python and `uv` only. The image has Python 3.14 and uv but no node. Inferred checks and installs cover `uv.lock` projects without private dependencies; the inferred install carries the PyPI registries (`pypi.org`, `files.pythonhosted.org`) so the window opens. The measured image has `python3`, `uv`, `pip`, `git`, `make`, `curl`, `docker`, `jq` and lacks node, go, java, mvn, gradle, cargo, ruby, gcc and gitleaks (2026-12-30).
- Private git dependencies fail the baseline unless the repo vendors them (Gatehouse does; `vendor/` is protected). Host-built wheels or a registry proxy are a later change.
- A check that needs a network resource the install did not fetch (an image the baseline never pulled) fails closed.
- A Docker image pulled in the window needs four Docker Hub hosts; a missing host fails the install and the failure reason names it from the policy log.
- `run_subset` (old tests against new code) is not wired: `notes` says "old-tests check skipped".
- Templates as a dependency cache are not built. Snapshots were cheap on a small VM (1 s save, 4 s boot) but took 278 s after a Docker-heavy run (cause unknown), so measure before relying on them.
- `gitleaks` is used when installed (`harness setup` warns when not). The wrapper was tested with a stand-in binary that writes the documented JSON report, not with the real one.
- Per-VM cost on the Gatehouse backend: about 15 s install plus about 58 s image pulls, 25 s unit tests; the integration suite takes about 4m45s and passed with the network closed.
- A single run of the Gatehouse integration test once hung for over 30 minutes (probably a `docker pull` that stalled until the install timeout); a rerun finished in under 4 minutes. Not reproduced.
- Not tested: a patch containing a Unicode-normalisation path trick, a base commit that contains submodules or symlinks (symlinks are materialised as links, submodules skipped), shallow clones.
