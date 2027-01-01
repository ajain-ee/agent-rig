## Why

Today the environment for a repo is one shell string, `install`, plus a host list. It has no identity, no place for a multi-step setup, no guard against the boot-time races the S10 spike found (the `apt-get update` lock, copied files owned by the host uid), and it puts the whole source tree in the VM while the network is open. The baseline cache key does not say which environment produced a result, and which files mean "dependencies changed" comes from a hardcoded table (`LOCKFILES`, which has no Maven or Gradle entry). The language-agnostic track (S10 to S18) needs a setup that a model can write for any stack and that the harness can replay without understanding it, so the harness stays a neutral referee (`docs/threat-model.md`, `docs/stories.md` S12).

## What Changes

- Add a **recipe**: a free-form setup script in the repo plus a few declared facts, under a new `recipe:` policy key. The harness reads the script from the **base commit**, stages it **outside the tree**, runs it unread, and adds its path to the protected paths. `install:` keeps working as a one-step recipe; giving both is a policy error.
- Add `recipe.window_inputs` (opt-in): only these files enter the VM while the network window is open; the rest of the tree is copied after the window closes and the network is verified closed. Absent means the whole tree, as today. The same declaration replaces the `LOCKFILES` table as the trigger for "dependencies changed", and the table stays only as the fallback for policies that declare nothing.
- Add a harness-owned **prelude** with two stack-free guards, versioned: wait for the boot-time `apt-get update` to finish before the window opens, and own the copied tree as the exec user (already done by `chown_tree`). A new item must be stack-free and must fail intermittently or invisibly at discovery.
- Run everything through the single `prepare()` seam so the baseline, the gate and the writer VM replay the same recipe.
- Record the **environment fingerprint**: the sandbox image identity, the prelude version, and the output of optional `recipe.fingerprint` probe commands (run after the window closes). Add the recipe digest, prelude version and a format bump to the baseline cache key. The image identity and probe outputs are stored with the entry and the image identity is checked against the VM about to use the baseline.
- When a check fails and the sandbox log shows hosts blocked after the window closed, name those hosts in the failure text as an incomplete recipe.
- Add `recipe.notes` (bounded free text) so the setup agent or a human can record why a command was chosen.
- **BREAKING:** the baseline cache key changes, so every cached baseline is rebuilt once. Unchanged: `install:` behaviour, `network.registries`, the `lockfile-changed` finding kind (its meaning widens to "a declared install input changed").

## Capabilities

### New Capabilities
- `recipe-contract`: the `recipe:` declaration, loading the script from the base commit, size and path rules, protected-path and exclusivity rules, the recipe digest, and how the script is staged and run.
- `environment-prelude`: the harness-owned guards that run before any recipe, their versioning, their admission rule, and their events.
- `window-inputs`: staged copy so only declared inputs are in the VM during the window, and the declared-input trigger for reinstalling.
- `environment-fingerprint`: the image identity, the prelude version and the probe outputs recorded with a baseline, and the check that a baseline is reused only in the environment that produced it.

### Modified Capabilities
- `policy-loading`: new `recipe` key validation; `install` and `recipe.setup` are mutually exclusive; the policy hash still covers the file bytes.
- `dependency-install`: the install phase is the recipe run, with the prelude before it and the fingerprint after it; staged copy ordering; lockfile trigger becomes declared-input trigger; blocked-host attribution in failure text.
- `baseline-cache`: the key adds the recipe digest and prelude version; the entry stores the fingerprint; a baseline is reused only when the image identity matches.
- `gate-run`: the gate VM replays the base commit's recipe against the candidate tree.
- `sandbox-adapter`: a way to read a VM's image identity, and a copy-in that may add files to an existing directory.
- `sandbox-file-transfer`: copy-in into an existing directory adds files and overwrites same-named ones.

## Impact

- Code: `src/harness/policy.py`, `src/harness/gate/prepare.py` (prepare pipeline), `src/harness/gate/baseline.py` (key, stored fingerprint), `src/harness/gate/gate.py` and `src/harness/writer/vm.py` (build the same spec), `src/harness/gate/paths.py` (`LOCKFILES` fallback), `src/harness/sandbox/base.py` and `sbx.py` (image identity, merge copy), `src/harness/doctor.py` (recipe checks), `src/harness/final_verdict.py` (finding text).
- Docs: new `docs/recipe-contract.md`; fix `docs/gate-contract.md` (the image identity is exposed by `sbx inspect --format json`); update `docs/policy-and-run-store-contract.md` and `docs/stories.md`.
- Tests: prepare ordering with a fake adapter (prelude, staged copy, script outside the tree, restart, probe, rest of tree), policy validation, key and entry format, reuse refusal on image mismatch; a live check of the merge copy and the image identity on `sbx`.
- Cost: no model tokens. The prelude wait overlaps the copy, so it adds little. Staged copy adds one more copy and one more `chown_tree` when `window_inputs` is declared. Every cached baseline is rebuilt once.
- Out of scope, by decision: machine admission and the assurance facts (recipe admitted, environment replayed, observation pinned), which are the follow-up change `s12b-recipe-admission`; the host catalog and unknown-host queue (S13); the proof record and drift feedback (S14); the setup agent (S16); repair and ratchet (S17); monorepo roots (S18); the snapshot cache (its own change); choosing a different sandbox image; services such as databases.
