## 1. Live spikes (results recorded in `docs/recipe-contract.md`; nothing else starts on an assumption they decide)

- [x] 1.1 On a real `sbx` VM: does `sbx cp` of a directory into an existing directory add files, overwrite same-named ones and keep destination-only files? Record the result and the fallback decision (in-VM `cp -a` from a scratch directory)
- [x] 1.2 Read `sbx inspect <vm> --format json` for the `claude` and `shell` agents: the field name for the image identity, whether two VMs from one image agree, and whether an identity can be read without creating a VM (design open question 1)
- [x] 1.3 Check that the exec user's `$HOME` exists, is writable, and survives the window restart, so the script can be staged under `$HOME/.harness-recipe/`
- [x] 1.4 Check the `apt-idle` guard: polling `/proc/*/comm` for `apt-get`, `apt`, `dpkg` on a freshly booted VM waits for the boot update (about 10 s) and returns at once afterwards, with no package beyond the base image
- [x] 1.5 Measure `chown_tree` over a tree that holds an installed dependency directory (tens of thousands of files) to decide between chown of the whole tree and chown of the copied paths only

## 2. Adapter

- [x] 2.1 Add `image_identity(handle) -> str | None` to the `SandboxAdapter` protocol and to `SbxAdapter` using the field from 1.2; unknown returns `None` and never raises
- [x] 2.2 Implement it in `tests/fakesbx.py` (configurable identity, per-VM) so the prepare and baseline tests can exercise match, mismatch and unknown
- [x] 2.3 Make `copy_in` merge behaviour explicit in `SbxAdapter` (or implement the fallback from 1.1) and in the fake; tests for the three `sandbox-file-transfer` scenarios
- [x] 2.4 Adapter tests: identity available, two VMs agree, not reported

## 3. Policy

- [x] 3.1 Add the `recipe` key to `validate_policy`: `setup`, `window_inputs`, `fingerprint` (at most 8), `notes` (at most 2,000 characters), unknown-key and type errors, path rules for `setup` and patterns
- [x] 3.2 Reject a policy with both `install` and `recipe.setup`
- [x] 3.3 Carry the recipe on `Policy`; add `recipe.setup` to `policy.protected` on load so `may_change` cannot remove it; do not protect `window_inputs`
- [x] 3.4 Policy tests for every scenario in the policy-loading delta spec

## 4. Recipe loading and digest

- [x] 4.1 New module `src/harness/recipe.py`: read the script with `tree_entry` and `show_blob` from the base commit (regular file, 256 KiB cap, not a symlink or submodule); failures map to `ESCALATE(policy)` naming the path
- [x] 4.2 Compute the recipe digest from the canonical document (effective step, window inputs, fingerprint commands, prelude version); exclude `notes`
- [x] 4.3 Resolve `window_inputs` against the base tree with `path_match`: regular files only, inside `root`, cap of 2,000, a clear failure before any VM exists
- [x] 4.4 Build the environment spec in one function from `(policy, repo, base_sha)` and return it to the baseline, gate, writer VM and discover proof instead of each building a `PrepareSpec`
- [x] 4.5 Tests for every scenario in `recipe-contract` (base read, symlink, size, digest, exclusive, install-only policy)

## 5. Prelude

- [x] 5.1 New module `src/harness/gate/prelude.py` with `PRELUDE_VERSION` and named guards; each guard declares `reason`; implement `apt-idle` (60 s cap, `prelude.apt-timeout` event, never a failure) and register the existing ownership step as the second guard
- [x] 5.2 Log one event per guard with outcome and duration
- [x] 5.3 Tests: update running, nothing running, lock never released, no setup step, every guard has a reason, no stack name appears in guard names or commands

## 6. Prepare pipeline

- [x] 6.1 Reorder `prepare()` per design D4: stage 1 copy (declared inputs, or the whole tree when none or no window), chown, stage the script outside the tree, prelude, open window, run, revoke in `finally`, restart, probe closed, stage 2 copy and chown, hidden files, fingerprint probes
- [x] 6.2 Run the script directly when it starts with `#!` (after `chmod u+x`), otherwise with `sh`; add no options or wrapper; map a non-zero exit like a failed install
- [x] 6.3 Return the fingerprint, the log mark and the blocked hosts on `PrepareResult`
- [x] 6.4 Keep the hidden-file rule: nothing confidential before the window is confirmed closed; stage 2 never happens when a host is still reachable
- [x] 6.5 Tests with the fake adapter for every scenario in `window-inputs` and the install-phase scenarios of `dependency-install`, including the order of calls and the candidate-edited-script case

## 7. Fingerprint and baseline cache

- [x] 7.1 Run the fingerprint probes after the network is confirmed closed (30 s each, 2 KiB output, failure recorded and never fatal); tests for the five `environment-fingerprint` probe scenarios
- [x] 7.2 Add recipe digest and prelude version to `KeyParts`, bump `FORMAT`, store the fingerprint (image identity and probe outputs) in the entry and in the run's `baseline.json`
- [x] 7.3 Reuse check: compare the image identity of the VM about to use a cached baseline with the recorded one; on a known mismatch discard the entry and rebuild once; a second mismatch ends `ESCALATE(infra)` naming both; unknown never forces a rebuild
- [x] 7.4 Tests for every scenario in the baseline-cache delta and the reuse scenarios, including an old-format entry and a script-only change

## 8. Gate, writer VM and the install-input trigger

- [x] 8.1 Switch `gate/gate.py`, `gate/baseline.py` and `writer/vm.py` (and the discover proof) to the spec builder; record the recipe digest and image identity in the gate record and the run log
- [x] 8.2 Replace `lockfile_changed` with a policy-driven function: declared `window_inputs` when present, otherwise the existing `LOCKFILES` fallback; keep the `lockfile-changed` kind and widen its message to name the changed input
- [x] 8.3 Confirm `classify_install` still maps a failure after an input change as retryable, and every other failure as before
- [x] 8.4 Tests: Maven-style `**/pom.xml` input, `go.sum` not flagged when only `go.mod` is declared, fallback unchanged for an `install`-only policy, gate runs the base script when the candidate edits it

## 9. Blocked-host attribution

- [x] 9.1 Record the blocked-host counts from the policy log after the window closes and the VM restarts; after the checks run, diff the log and collect grown blocked hosts, excluding `*.docker.internal` and loopback
- [x] 9.2 Add the named hosts as a note on a failed, broken or report-less check in the gate and in the baseline failure text; never change the verdict on it
- [x] 9.3 Tests for the three `dependency-install` attribution scenarios

## 10. Doctor, docs and verification

- [x] 10.1 `doctor`: report that the script exists at base and is within the caps, that `window_inputs` patterns match a file (warn on none), that `install` and `setup` are not both set, and show the recipe digest and prelude version; adapt the four install-specific lines to the effective setup step
- [x] 10.2 Write `docs/recipe-contract.md` (the recipe, the prelude admission rule, image notes, replay, digests, staged copy, spike results); fix the image-identity statement in `docs/gate-contract.md`; update `docs/policy-and-run-store-contract.md` and the S12 story status in `docs/stories.md`
- [x] 10.3 Run the whole suite and the live integration tests on `sbx`: an `install`-only policy behaves as before apart from the prelude and the rebuilt baseline, and a `recipe` policy with `window_inputs` runs end to end on one real repo
- [x] 10.4 Re-read the specs of this change against the code and confirm every scenario has a test that would fail without the change
