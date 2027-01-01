# Recipe contract (S12, change `s12-recipe-replay`)

The environment for a repo is a **recipe**: a free-form setup script in the repo plus a few declared facts. The harness reads it from the base commit, stages it outside the tree, runs it unread, and records what it asked for (recipe digest) and what it got (environment fingerprint). It never interprets the script and names no stack.

## Declaration (`.harness.yaml`)

```yaml
recipe:
  setup: .harness/setup.sh          # optional: a regular file in the repo
  window_inputs: [go.mod, go.sum]   # optional: globs relative to `root`; absent means the whole tree
  fingerprint: ["go version"]       # optional probe commands, at most 8
  notes: "why these commands"       # optional, at most 2,000 characters
network: {registries: [proxy.golang.org]}   # unchanged: the hosts of the window
install: "uv sync --frozen"         # unchanged: a one-step recipe. Giving `install` and `recipe.setup` is a policy error.
```

Policy errors name the key (`recipe.setup`, `recipe.window_inputs[0]`, `recipe.fingerprint`, ...). A setup path or pattern may not be absolute or contain `..` or a backslash.

## The script

- Read with `git` from the **base commit** (`tree_entry` + `show_blob`): a regular file (no symlink, no submodule) of at most 256 KiB. Anything else ends the run `ESCALATE(policy)` (`bad-policy`) naming the path. `load_policy` checks this, so it fails before any VM exists.
- Staged by the host into `/home/agent/.harness-recipe/<name>` (owned by the exec user, outside `/work`). In a gate the tree holds the candidate's files; the copy in the tree is never run.
- Run from the project workdir: directly after `chmod u+x` when the first line starts with `#!`, otherwise `sh <file>`. No `set -e`, no wrapper. A non-zero exit fails the install like a failed `install` (retryable in a gate after a declared input changed, otherwise infra). **A zero exit proves nothing**: only the checks, offline, in a fresh VM, prove the recipe.
- The script path is added to `policy.protected`, and a `may_change` pattern cannot opt it out (`prepare_candidate(locked=...)`). `window_inputs` are not protected: changing one is the `lockfile-changed` finding.

## Digest

`recipe_digest` = SHA-256 of a canonical document: the effective setup step (SHA-256 of the script bytes, or the `install` string), `window_inputs`, `fingerprint` commands, and `PRELUDE_VERSION`. `notes` is excluded. The policy hash covers the YAML bytes but not the script bytes, which is why the digest exists. One function (`recipe.build_spec(policy, repo, base_sha)`) builds the `PrepareSpec` for the baseline, the gate and the writer VM, so all three record the same digest (events `baseline.ended`, `gate.vm`, `writer.vm`; gate record fields `recipe_digest`, `image_identity`).

## Prepare order (`gate/prepare.py`)

```
require /work absent
stage 1: copy declared window inputs only (or the whole tree when none are declared, or no window opens)
stage the script outside the tree
prelude: apt-idle, owned-tree                 (only when there is a setup step; else just chown)
open the window for network.registries
run the setup step            -- finally: revoke
restart, probe every host closed
stage 2: copy the whole tree into /work, chown   (only when stage 1 was partial)
hidden files                                   (only after the window is confirmed closed)
fingerprint probes                             (network closed, 30 s and 2 KiB each, never fatal)
```

`window_inputs` matches regular files (no symlinks) of the tree under `root`, at most 2,000; `**/x` also matches `x` at the root. A window that will not close ends `ESCALATE(infra)` and the rest of the tree is never copied. Stage 2 is a merge: the tree's content wins over a declared input the recipe rewrote; a file only the recipe created survives. Too few inputs fail the install loudly (its failure text is recorded).

## Prelude (`gate/prelude.py`, `PRELUDE_VERSION` = 1)

Named guards, each idempotent, each with a `reason`. Order: `apt-idle` (wait until no `apt-get`, `apt` or `dpkg` process exists, polling `/proc/*/comm`, at most 60 s; a timeout is the event `prelude.apt-timeout`, never a failure), then `owned-tree` (the existing `chown_tree`). One event `prelude.guard` (name, outcome, seconds) per guard. A VM with no setup step pays no wait.

**Admission rule for a new guard:** it is stack-free (no language, package manager, build tool or test runner is named; the base OS's own package index is not a stack) **and** it fails intermittently or invisibly at discovery, so a recipe author cannot be relied on to find it. Anything else is **image notes** (text for the recipe author, for example an empty JDK truststore) and a line in the recipe. Changing a guard means bumping `PRELUDE_VERSION`; it is in the digest and the cache key.

## Fingerprint and baseline reuse

The fingerprint is the image identity (`image_digest` from `sbx inspect --format json`, or unknown), the prelude version and the probe outputs `{command, exit, state, output, truncated}`. It is **provenance, not proof** (a script can print anything). It is stored in the baseline entry and in the run's `baseline.json`. The cache key adds the recipe digest and the prelude version; `FORMAT` is 3, so older entries are ignored and rebuilt once.

Reuse: a gate VM whose image identity is known and differs from the recorded one raises `ImageMismatch`; the orchestrator discards the entry and rebuilds the baseline once, then retries the gate; a second mismatch ends `ESCALATE(infra)` naming both identities. An unknown identity on either side never forces a rebuild. The writer VM runs the `claude` image, a different image from the `shell` baseline VMs, so its identity is logged (`writer.vm`) and not compared.

## Blocked hosts

After the window closes and the VM restarts, the harness records the blocked-attempt count per host. After the checks, a host whose count grew (not `*.docker.internal`, not loopback) is named in a note on a check that failed, broke or left no report ("a recipe that did not warm them is incomplete"): in `GateRun.notes` and in the `BaselineInfra` text. It is evidence only; the verdict never changes because of it.

## Install input trigger

With `window_inputs` declared, a changed file matching one (relative to `root`) is the `lockfile-changed` finding and makes a failed install retryable. With none declared, the `LOCKFILES` table applies as before (`go.sum` is not flagged when only `go.mod` is declared).

## Spike results (2026-01-01, `sbx` v0.57.0, shell and claude images)

| Question | Result |
|---|---|
| 1.1 `sbx cp` of a directory onto an existing directory | **Does not merge.** `cp d2 vm:/work` nests it as `/work/d2`; `cp d2/. vm:/work` exits 0 and copies nothing. Copying a single file onto an existing path overwrites it. The adapter therefore copies a directory onto an existing one into `/tmp/harness-merge-<id>` and merges in the VM with `cp -a --no-preserve=ownership` as root, then removes the scratch directory. Adds, overwrites and keeps destination-only files (checked live); `prepare` chowns afterwards. |
| 1.2 image identity | `sbx inspect <vm> --format json` has `image_digest` (`sha256:...`) and `kits[]`; the same for two VMs of one image; `shell` and `claude` differ. It is read from a VM; `sbx ls --json` does not list it, so it cannot be read before a VM exists. The digest is therefore checked against the VM about to use the baseline, not put in the key. |
| 1.3 `$HOME` | `/home/agent`, owned and writable by the exec user, file survives `sbx stop` and the next exec. Script staged under `/home/agent/.harness-recipe/`. |
| 1.4 `apt-idle` | On a freshly created `shell` VM the guard returned at once (0 waits) and no apt process was listed; the boot-time update was not observed in that run, so the wait itself is covered by fake-adapter tests only. |
| 1.5 `chown_tree` cost | 30,000 files (300 directories of 100) copied in 3.7 s; `chown -R` over them took 0.5 s. Decision: chown the whole tree. |
