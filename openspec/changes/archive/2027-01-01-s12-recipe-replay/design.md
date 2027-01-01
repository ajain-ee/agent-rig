## Context

Today `prepare()` (`gate/prepare.py`) is the single seam that makes a VM ready: copy the whole tree, `chown_tree`, open the window for `network.registries`, run `sh -c <install>`, revoke, restart, probe closed, copy hidden files. The baseline, the gate and the writer VM all build a `PrepareSpec` from the policy and call it, so each of them replays the install in a fresh VM already. Each baseline probe round is a separate fresh VM too (`min_runs` is 2, `max_runs` 3).

What is missing, from the S10 spike and the threat model (`docs/threat-model.md`):

| Gap | Evidence |
|---|---|
| The setup is one string, with no identity | Not part of the baseline key beyond the string itself |
| A boot race the agent cannot be relied on to find | Every VM boot runs `apt-get update` for about 10 s; the lock failure is intermittent |
| The whole tree is in the VM while the network is open | A `PUT` reached `storage.googleapis.com` in the window |
| "Dependencies changed" is a hardcoded table | `LOCKFILES` has no Maven or Gradle entry |
| The cache key does not name the environment | The sandbox image digest is exposed by `sbx inspect --format json` (S10), the cache key only has the `sbx` version |
| A failed check does not say a host was blocked | The policy log has it; only a failed install reports it today |

Constraints: the harness stays stack-neutral (no stack name in code paths), the recipe is never interpreted, every control runs on the host or at the sandbox edge, and `install:` policies keep working unchanged. Admission and the assurance facts are the follow-up `s12b-recipe-admission`; this change only records the data they need.

## Goals / Non-Goals

**Goals:**
- A recipe a model or a human can write for any stack, declared in the policy, read from the base commit, run unread outside the tree.
- One seam for baseline, gate and writer, so they replay the same thing.
- A prelude that removes intermittent boot races without naming a stack.
- Only declared files in the VM while the window is open, when the recipe asks for it.
- A baseline that says which environment produced it and is not reused in another.

**Non-Goals:**
- Judging whether a recipe is trustworthy (admission, assurance facts): `s12b-recipe-admission`.
- The host catalog, unknown-host queue, host learning (S13). `network.registries` stays the host list.
- The proof record and drift feedback (S14), the setup agent (S16), repair (S17), monorepo roots (S18).
- A snapshot cache, image selection, services such as databases, stack-specific prelude items.
- Removing `LOCKFILES` and the stack-specific default protected list outright; this change only stops depending on them when a recipe declares its inputs.

## Decisions

**D1. One builder for the spec.** `prepare()` keeps its place. Its input grows from `PrepareSpec` (install, root, registries) to a spec built by one function from `(policy, repo, base_sha)`: the effective setup step, the staged script, the window inputs, the fingerprint commands, the digest. Baseline, gate, writer VM and the discover proof all call that function instead of building a `PrepareSpec` four times. *Alternative:* extend each caller. Rejected: four copies already exist and S16 adds a fifth.

**D2. Declaration lives in `.harness.yaml`, the script is a separate file.**

```yaml
recipe:
  setup: .harness/setup.sh          # optional, path in the repo
  window_inputs: [go.mod, go.sum]   # optional, globs relative to `root`; absent means the whole tree
  fingerprint: ["go version"]       # optional probe commands, at most 8
  notes: "why these commands"       # optional, at most 2000 characters
network: {registries: [...]}        # unchanged
install: "uv sync --frozen"         # unchanged; a one-step recipe
```

`install` and `recipe.setup` together are a policy error. `recipe` with neither is valid (inputs and probes around no setup are harmless and keep the shape uniform). *Alternative:* a new `.harness/recipe.yml`. Rejected: a second file needs its own base-commit read, validation, hash and protection, and the policy file already has all four. The cost is that the policy file grows; it stays small because the script is free-form.

**D3. The script is read from base, staged outside the tree, run unread.**
- The path must be relative, with no `..` and no `\`, a regular file at the base commit (`tree_entry`, not a symlink or submodule), at most 256 KiB, read with `show_blob`. Anything else is a policy error (`ESCALATE(policy)` as today).
- The host copies it to a directory the exec user owns outside the tree (default `$HOME/.harness-recipe/`), never into `/work`. In the gate the tree holds the candidate's files, so a candidate's copy of the script could otherwise be what runs.
- Run it from the project workdir. With a first line starting `#!` run it directly after `chmod u+x`; otherwise `sh <file>`. The harness adds no `set -e`, no `pipefail`, no wrapper: it does not change what the author wrote.
- A non-zero exit fails the install (necessary). A zero exit proves nothing (not sufficient): only the checks, offline, in a fresh VM prove the recipe.
- The script path is added to the policy's `protected` paths in the loaded `Policy`, and `may_change` cannot remove it. `window_inputs` are not protected: a candidate may change a lockfile (that is the `lockfile-changed` finding).
- The recipe digest is the SHA-256 of a canonical document: effective install line or script bytes, window inputs, fingerprint commands, prelude version. The policy hash already covers the `recipe` block bytes but not the script bytes, which is why the digest exists.

**D4. Prepare pipeline.**

```
 _require_absent(/work)
   stage 1: copy window inputs only (or the whole tree when none are declared or no window opens)
   chown_tree
   stage the script (outside the tree)
   prelude: wait until apt is idle            (overlaps the copy; see D6)
   open the window for network.registries
   run the setup step            ── finally: revoke
   restart, probe every host closed           (unchanged)
   stage 2: copy the whole tree into /work, chown_tree     (only when stage 1 was partial)
   hidden files                                (unchanged: after the window is confirmed closed)
   fingerprint probes                          (network closed, exec user, capped)
   return handle, install result, blocked hosts, fingerprint, log mark
```

`window_inputs` takes effect only when a window opens. With no registries there is no window, so nothing is gained by staging and the whole tree is copied. The hidden-file rule stays: nothing confidential enters before the window is confirmed closed.

**D5. Staged copy semantics.** Stage 1 copies a host-built directory of the files that match `window_inputs` (regular files only, inside `root`, at most 2,000 files). Stage 2 copies the whole tree into the existing `/work`. The merge adds files and overwrites same-named ones, so a declared input the recipe rewrote is replaced by the tree's content: the tree is the truth, and a file only the recipe created survives. *Alternative:* copy only the files not yet present. Rejected for now: the host would compute a remainder list for a rare case; re-sending a few manifests costs nothing. Whether `sbx cp` merges into an existing directory is recorded in S10 but not re-measured; a live spike is the first task, with an in-VM `cp -a` from a scratch directory as the fallback that does not depend on it.

**D6. Prelude.** A module of named guards, each a guard plus a fix, each idempotent, with an integer `PRELUDE_VERSION` that is part of the recipe digest. Two items, both stack-free:
- `apt-idle`: wait until no `apt-get`, `apt` or `dpkg` process exists (polling `/proc/*/comm`, so it needs no `procps`), at most 60 s, then continue. A timeout is an event (`prelude.apt-timeout`), not an error: if the lock is still held the recipe fails visibly.
- `owned-tree`: the tree belongs to the exec user (the existing `chown_tree`).
Rule for a new item, stated in `docs/recipe-contract.md`: stack-free, and intermittent or invisible at discovery. Everything else (for example an empty JDK truststore) is text in image notes and a line in the recipe. The wait runs just before the window opens, after the copy, so most of the boot-time wait is already spent. It is skipped when there is no setup step. *Alternative:* wait at VM creation. Rejected: it adds the full wait to every VM, including check-only runs.

**D7. Declared inputs replace the table as the reinstall trigger.** `lockfile_changed(changes, root)` becomes a function of the policy: when `window_inputs` is declared, a changed file that matches one (relative to `root`, using the existing `path_match`) is an install input change; otherwise the `LOCKFILES` fallback applies exactly as today. The `lockfile-changed` finding keeps its kind, because renaming an output that downstream consumers may match would break them for no gain; its message and the spec widen to "a declared install input changed". `classify_install` keeps its mapping (a failure after an input change is retryable, otherwise infra). The diff-size exemption in `intake.py` keeps using the table and `generated`; it is not the reinstall trigger and is left for S16.

**D8. The cache key is what was asked; the entry records what was got.**
- Key parts (computable before any VM exists): the existing parts, plus the recipe digest and `PRELUDE_VERSION`, and a format bump so old entries are ignored.
- Entry data: the environment fingerprint from the baseline VMs: image identity and the probe outputs (each `{command, exit, output}` capped at 2 KiB).
- Reuse check: the image identity of the VM about to use the baseline must equal the recorded one. The adapter gets `image_identity(handle)` (from `sbx inspect --format json`; the field name is verified in the first task). When a gate or writer VM reports a different identity, the baseline is discarded and rebuilt once before judging; a second mismatch ends the run `ESCALATE(infra)` naming both identities.
- Probe outputs are provenance, not proof: a recipe can print anything. They are recorded so `s12b` and S14 can tell "unobserved" from "seen", and so a reader can see which versions the proof ran on.
*Alternative:* put the image identity in the key. Preferred if `sbx` can report it without creating a VM (open question 1); otherwise it cannot be in a key computed before a cache hit avoids creating a VM.

**D9. Blocked-host attribution.** After the window closes and the VM restarts, record a mark of the policy log (per host, the blocked count). After the checks run, any host whose blocked count grew, excluding `*.docker.internal` and loopback, is named in the failure text of a check that failed, broke or had no report ("the check tried to reach: a, b; a recipe that did not warm them is incomplete"). The verdict engine stays pure: this is a note added by the gate and baseline layers next to the existing `GateRun.notes`, never a judgement. It is evidence only: test traffic (`example.com`, `localhost:PORT`) also lands in the log.

**D10. Doctor.** New lines: the script exists at base and is within the caps; `window_inputs` patterns match at least one file at base (warn on none); `install` and `setup` are not both set; the recipe digest and prelude version are shown. The four install-specific checks keep working on the effective setup step.

**D11. Adapter.** `image_identity(handle) -> str | None` (None when the sandbox cannot say: it is recorded as "unknown"; an unknown identity cannot prove a match but does not force a rebuild, so `s12b` can report the observation as unobserved). `copy_in` is specified to add files to an existing directory and overwrite same-named ones; the first copy still requires an empty destination.

## Risks / Trade-offs

- [`sbx cp` may not merge into an existing directory as the S10 notes say] → first task is a live check; fallback is an in-VM `cp -a` from a scratch directory.
- [`chown_tree` over a tree that now holds installed dependencies (for example `node_modules`) may be slow] → measure in the spike; if slow, chown only the copied paths.
- [`window_inputs` too narrow] → the install fails loudly in the window, the failure names blocked hosts and files, and the author widens the list; replay is the judge, never a guess.
- [The second copy overwrites an input the recipe rewrote] → the tree is the truth; documented in the contract. A recipe that needs its rewrite keeps it by writing a different file.
- [A hostile dependency can still leak the staged inputs and anything it can reach] → `window_inputs` reduces what is there, it does not remove the risk (`docs/threat-model.md` residual risk).
- [The script is arbitrary shell running with `sudo` and an open window] → nothing in this change inspects it; the controls are the closed network after the window, the base-commit read, the protected path, replay and the baseline, and the admission rules in `s12b`.
- [A check with no per-test evidence gets one baseline run, so it is replayed once] → `s12b` adds the second replay at admission; this change does not claim more.
- [The image identity may be unavailable without a VM] → see open question 1; the reuse check at VM creation is the fallback.
- [The prelude wait adds up to 60 s if apt never finishes] → an event, not a failure; it overlaps the copy; skipped with no setup step.
- [Every cached baseline is rebuilt once] → one-time cost; the format bump is the mechanism.

## Migration Plan

1. Land the live spikes (merge copy, image identity, script staging under `$HOME`, `apt-idle` guard) and record the results in `docs/recipe-contract.md`.
2. Add the adapter methods, the prelude and the `recipe` policy key behind unchanged defaults: a policy with only `install:` behaves as before, except for the new key parts and the prelude wait.
3. Switch the baseline, the gate and the writer VM to the single spec builder.
4. Turn on staged copy and the declared-input trigger (they do nothing without the new keys).
5. Bump the baseline format. Rollback: revert the format bump and the builder; policies using `recipe:` would then fail validation as an unknown key, so recipes are not committed before the change is stable.

## Open Questions

1. Can `sbx` report the image identity for the agent image without creating a VM (for example from a template listing)? If yes it goes in the key (D8) and the rebuild-on-mismatch path is not needed.
2. Is `$HOME` of the exec user always writable and stable across the window restart in the `claude` and `shell` images? The first task checks both.
3. Should `recipe.notes` appear in the report, or only in `doctor`? Proposed: `doctor` only for now.
4. Default cap of 8 probes and 2 KiB per output: confirm against a real recipe during S15.
