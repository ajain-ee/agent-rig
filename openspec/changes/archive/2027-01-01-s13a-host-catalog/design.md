## Context

`network.registries` in the repo's policy is the only thing that decides which hosts the install window opens for. Every window opens at one place: `prepare()` calls `adapter.allow_network(handle, spec.registries)` (`gate/prepare.py`). The other `network_allow` uses are the model injector's own host-side rule and are not registry windows.

The environment for a run is built in one function, `build_spec(policy, repo, base_sha)` (`recipe.py`). The baseline (`gate/baseline.py`), the gate (`gate/gate.py`) and the writer VM (`writer/vm.py`) all call it, and discover's proof runs through `run_baseline`, so it does too. `build_spec` already raises `RecipeError` before any VM exists. That makes it the earliest point where a host can be refused, and the one point no path skips.

Facts this design relies on, read from the code:

- The policy's host grammar (`policy._HOST_RE`) accepts a bare `*` and `*` anywhere in a name. A catalog that used the same grammar and pattern matching would let one entry approve everything.
- `Run.root` is the store root (`$HARNESS_HOME`, default `~/.harness`); a run lives at `root/runs/<id>`. `safefs` gives symlink-refusing reads and `O_APPEND` writes with mode 0600.
- `runstore.EVENTS` is a closed set: logging an unknown event raises.
- `orchestrate.execute` runs the baseline first and maps `RecipeError` to `ESCALATE(bad-policy)`. The gate maps it to `GateInfra`; the writer VM to `WriterSetupError`.
- `doctor` and `init` exist in code, but their specs are still in the unarchived `s8-doctor-and-init` change.

Stakeholders: a security owner (approves hosts, is not the repo author), a repo author (writes the policy and cannot approve), and the unattended harness (must fail closed and say what to do).

## Goals / Non-Goals

**Goals:**
- A host outside the catalog is never opened, on any path: baseline, gate, writer VM and discover's proof.
- No catalog means no window. There is no fallback.
- The repo cannot influence the catalog: not its location, not its contents.
- A denial is visible (the run names the host and the catalog path), durable (a queue record) and routable (its own escalation reason).
- Each claim is verified at the level that can actually prove it: a unit test on the fake sandbox for "never called", a real `sbx` test for "unreachable".

**Non-Goals:**
- Method restriction and the `revoke_network` L7 fix (S13b). The catalog format leaves room for it (a `version` key) but has no field for it.
- Host learning or proposals from install logs (S13c).
- A command that writes the catalog or approves queued hosts. Approval is a human edit of an org-owned file.
- Hosts opened for the model injector.
- Wildcard coverage, port coverage and ecosystem groups. Matching is exact (D2).

## Decisions

### D1. The catalog is one strict YAML file under the store root

`$HARNESS_HOME/hosts.yaml`, read with the same strict YAML loader the policy uses (no aliases, no duplicate keys).

```yaml
version: 1
hosts:
  - host: pypi.org
    ecosystem: python
  - host: storage.googleapis.com
    ecosystem: go
    risk: multi-tenant
```

- Top level: `version` (must be `1`) and `hosts`. Unknown keys are rejected, so a typo cannot silently drop an approval, and S13b can add a field under a new version.
- Entry: `host` (required), `ecosystem` (required, lowercase label), `risk` (optional, one of a closed set that today holds `multi-tenant`).
- A host is `name` or `name:port`, lowercase, with no trailing dot. A wildcard is allowed only as a leading `*.` followed by a name with at least two labels (`*.gradle.org`). A bare `*`, `*.com` and a `*` anywhere else are rejected. Duplicate hosts (case-insensitive) are rejected.
- The file is read through `safefs`: a symlink is refused, and there is a size cap. It is read only when a window would open (the policy lists hosts and has a setup step), so a repo with no network needs no catalog and a broken catalog does not stop it.
- A missing file, an unreadable file and an invalid file all mean "no host is approved". The error says which.

Alternatives considered:
- **Location named in the repo policy, or an env var a repo can set.** Rejected: the repo must not influence the control. The environment of the host process is not repo-controlled, and `$HARNESS_HOME` is already how the run store is found.
- **JSON or TOML.** Rejected: the project already has a strict YAML loader and error style; a second format adds surface.
- **Reuse the policy's host grammar.** Rejected: it accepts `*`.

### D2. Matching is exact and case-insensitive; a wildcard matches only itself

A policy host is approved when its lowercased string equals a catalog entry's string. A catalog `*.gradle.org` approves only a policy entry written `*.gradle.org`, not `plugins.gradle.org`. A catalog `h` does not approve `h:8443`, and `h:8443` does not approve `h`.

This is deliberately conservative. The sandbox's handling of a portless host and of `*` is not documented in the S10 notes, so any "covers" rule would rest on an assumption about what `sbx` opens. With exact matching, what the catalog lists is the same string that reaches `sbx policy allow`, whatever `sbx` does with it. The cost is verbosity: a Gradle build lists nine hosts, as the S10 spike found. That is also the point of a catalog: a person reads the list.

Alternatives considered:
- **Suffix coverage (`*.x.com` covers `a.x.com`).** Rejected for now: a larger approved set than the reviewer sees, resting on an unverified assumption. It can be added later as its own change with a real-`sbx` test.
- **Port-agnostic matching.** Rejected: a port can be the difference between a package registry and another service on the same host.

### D3. The check sits in `build_spec`, and `prepare()` refuses an unchecked window

`build_spec` takes a required keyword, `hosts`, a small `HostGate` built from the run. When the policy lists hosts and has a setup step, it asks the gate to approve them. The gate loads the catalog, compares, and on a miss records the denial (D5) and raises `HostsNotApproved(RecipeError)` with the hosts and the catalog path. Nothing has been created yet, so `allow_network` cannot be reached.

`PrepareSpec` gets a flag, `hosts_checked`, set only by `build_spec`. `prepare()` raises a `SandboxError` subclass (`WindowNotAuthorised`) when it would open a window for a spec whose flag is false. The default is false, so a caller that builds a spec by hand gets a refusal, not a bypass.

Alternatives considered:
- **Check only in `build_spec`.** Rejected: a later caller that builds `PrepareSpec` directly would skip the control without any failure. The guard costs one condition and turns a silent hole into a loud error.
- **Check only in `prepare()`.** Rejected: it runs after VM creation and the copy, and the denial would surface as an infra error from deep in the pipeline instead of a clear policy-level stop.
- **Load the catalog inside `build_spec` from the environment.** Rejected: tests and `execute` already pass the store root explicitly; a hidden environment read makes tests depend on process state. The `HostGate` is built from `run.root`, which all three callers already hold.

### D4. Its own escalation reason: `host-not-approved`

`bad-policy` means the policy file cannot be read or fails validation. An unapproved host is not that, and the remedy differs: the policy owner edits the host-level catalog, and the repo author cannot fix it. A consumer that routes on the reason would send it to the wrong person.

`orchestrate.execute` catches `HostsNotApproved` before `RecipeError` and ends the run `ESCALATE(host-not-approved)`, with the hosts and the catalog path in the detail. An invalid or missing catalog uses the same reason, because the run cannot tell which hosts are approved and the owner is the same person.

The gate and the writer VM keep their existing `RecipeError` handling (`GateInfra` and `WriterSetupError`). The baseline runs first, so they can only see a denial if the catalog changes during a run. That stays an infra stop with the hosts named; it does not need its own path.

`host-not-approved` is added to the reason vocabulary in `run-store`, the PRD's list and the report label code. `runstore.EVENTS` gains `hosts.denied`.

### D5. The queue is one append-only JSON-lines file; aggregation happens on read

On a denial, `HostGate` appends one line per denied host to `$HARNESS_HOME/hosts/pending.jsonl` with `safefs.append_text` (`O_APPEND`, no symlink, mode 0600), and logs `hosts.denied` in the run log. A line holds: `host`, `run_id`, `recipe_digest`, `reason` (`not-in-catalog`, `no-catalog` or `catalog-invalid`), `ts`. A line is far below the size at which concurrent `O_APPEND` writes can interleave, so two runs can record at the same time without a lock.

Recording is best-effort and never changes the outcome. If the write fails (a full disk, a symlinked file), the run still ends `ESCALATE(host-not-approved)` with the hosts named, and the detail adds a note that the queue was not updated. The denial is the control; the queue is only how the owner finds out.

`harness hosts pending` reads the file and prints one row per host: count, first seen, last seen, and the most recent run. It is read-only. A torn or malformed line is skipped and counted, never fatal. Every value is printed through the existing `printable` sanitiser: the host strings passed the policy's grammar, but a hand-edited queue file must not be able to inject terminal escapes.

Why a host-level file and not only a per-run record: the person who acts (the policy owner) works at the host level, across runs. The run log event still links each denial to its run. `docs/stories.md` said "in the run store"; the store root is the same directory, and the story wording is updated.

Alternatives considered:
- **One file per denial under `hosts/pending/`.** Rejected: more files and no benefit at this volume, and aggregation would need a directory scan.
- **A `harness hosts approve` command that writes the catalog from the queue.** Rejected for this change: it would turn "a person decides" into "a command copies what was blocked", which is the "allow whatever is blocked" mistake S10 measured. Approval stays a deliberate edit.
- **Deduplicate on write.** Rejected: it needs a read-modify-write and a lock. Counts and first/last times are computed on read.

### D6. Discovery drops hosts that are not in the catalog

`discover/guards.py` currently keeps a host when it is a default host or any source file names it, and a hostile file can name its own host. The guard now keeps a proposed host only when the catalog approves it, and notes each dropped host by name. The proposal can therefore only carry approved hosts, which preserves "a proposal never widens trust".

With no catalog, the proposal has no hosts, and a note says where the catalog goes and what to add. The proof then runs with no window, and an install that needs the network fails in the baseline with its usual reason. That failure is the correct signal: discovery cannot complete until the owner approves hosts.

### D7. One renderer for the catalog snippet, shared by the error, `doctor` and `init`

`hosts.snippet(hosts, path)` renders the exact YAML entries to add, with a placeholder ecosystem the reader must replace (it does not guess one). The denial error, `doctor` and `init` all use it, so the three cannot disagree.

`doctor` shows: whether the catalog exists and parses; each policy host that is not approved; a `multi-tenant` host in use, with the honest limit (the window is a mitigation, not a guarantee); and the kit hosts. The kit host list is a constant in `hosts.py`, so `doctor` and the docs share one source. `doctor` also warns when the catalog file is writable by group or others. Because `doctor` and `init` are specified in the unarchived `s8` change, their behaviour is specified under `host-catalog` in this change.

`init` prints the catalog path and the entries its policy needs. It never writes the catalog.

### D8. The catalog is not part of the baseline cache key

The cache key names what the environment produced: recipe digest, prelude version, tool versions, policy hash. The catalog decides what may open, not what was fetched. The same approved hosts give the same environment, so adding an unrelated host must not rebuild every baseline. A denied run never reaches the cache, because `build_spec` runs before the cache is read (`run_baseline` calls it first), which is the behaviour wanted: a cached baseline does not let a run skip the control.

### D9. Tests use a helper for directly built specs

About 30 existing tests build `PrepareSpec(registries=...)` directly to test window mechanics. With the guard from D3 they would all be refused. They move to one helper in `tests/` that builds a spec marked as checked. This is a real change to those tests, not a relaxation: the window-mechanics assertions stay as they are, and new tests cover the refusal itself.

## Risks / Trade-offs

- **[Breaking: every existing policy with hosts fails until a catalog exists]** → The error and `doctor` print the exact entries and the path. The change is documented as breaking. Projects with no `network.registries` are unaffected, because the catalog is read only when a window would open.
- **[Exact matching makes the catalog long]** → Accepted. A reviewer reads one line per host; hosts per stack are 1 to 9 (S10). Suffix coverage can come later with its own real-`sbx` test.
- **[A catalog entry with a typo or a missing port approves the wrong thing, or nothing]** → Nothing is approved on a mismatch, so it fails closed. `doctor` shows approved and unapproved hosts side by side.
- **[Anyone who can write `hosts.yaml` can approve anything]** → Out of the threat model: the control is against the repo and the VM, not against the host user. `doctor` warns on a group- or world-writable file, and the loader refuses a symlink.
- **[The queue grows without bound]** → Volume is one line per denied host per run. Rotation is left out; the listing skips bad lines and is linear in the file size.
- **[The kit host list drifts from what `sbx` really keeps open]** → The list comes from the S10 spike. See Open Questions.
- **[`prepare()` refusing unchecked specs breaks callers we did not find]** → A grep shows `PrepareSpec(` is built in `recipe.py` and in tests only. The refusal is loud and names the cause, so a miss surfaces in the first test run, not in production.
- **[The real-`sbx` test needs a working sandbox]** → It follows the existing integration tests: it is marked and skipped without `sbx`. The fake-sandbox tests carry the logic and run everywhere; the real test is the only thing that proves "unreachable", so the acceptance run on a real repo repeats it by hand.

## Migration Plan

1. Land the change. No data migration: the catalog and queue are new files, and the baseline cache is untouched.
2. Each host creates `~/.harness/hosts.yaml` with the hosts its policies need. The first failing run prints the entries, and `harness doctor` prints them before any run.
3. Rollback is reverting the change. A leftover `hosts.yaml` and `hosts/pending.jsonl` are inert.

## Open Questions

- How does `sbx` treat a portless host and a `*.` wildcard in `policy allow`? It does not change the safety of this change (matching is exact), but a later coverage rule depends on it. The real-`sbx` test should record what it observes.
- How is drift in the kit host list detected? One option is a real-`sbx` test that compares the constant with the sandbox's own policy listing, if `sbx` exposes one. To confirm during implementation; if it does not, the list stays documented, with the S10 date.
- Should the queue record carry the recipe script path or only its digest? The digest identifies the recipe; the host is the actionable part. Starting with the digest only.
