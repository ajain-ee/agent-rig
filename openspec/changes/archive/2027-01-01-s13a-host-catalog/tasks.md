## 1. Baseline and live checks (recorded in `docs/host-catalog-contract.md`; nothing else starts on an assumption they decide)

- [x] 1.1 Run the full test suite and record the result and the count, so later changes are compared with a known green baseline
- [x] 1.2 (waived: the test was written already flipped, see 5.2) Write the characterization test first, in `tests/test_discover_guards.py`: a host named only in a hostile source file, and listed in the proposal, is kept by the current guard. It passes today and documents the gap
- [x] 1.3 On a real `sbx` VM, record how `sbx policy allow network` treats a portless host, a host with a port, and a `*.` wildcard (what opens, and on which ports). Exact matching (design D2) is safe whatever this shows; the result is recorded for a later coverage rule
- [x] 1.4 On a real `sbx` VM, read the sandbox's own policy listing, if it has one, and compare it with the eight kit hosts. Record whether drift in the list can be detected by a test (design open question), and the date
- [x] 1.5 Count the places that build `PrepareSpec(` directly (`rg`), and list the tests, so the helper in 6.1 covers all of them

## 2. Catalog module

- [x] 2.1 New `src/harness/hosts.py`: `HostCatalog` (entries, lookup), `load_catalog(store_root)` reading `hosts.yaml` through `safefs` with the policy's strict YAML loader, a 64 KiB cap, and no symlink
- [x] 2.2 Validation per the `host-catalog` spec: `version: 1`, unknown keys, duplicates (case-insensitive), lowercase names, no trailing dot, a port only as `name:port`, a leading `*.` wildcard of two or more labels, closed `risk` set, lowercase `ecosystem` label. Each error names the entry or key
- [x] 2.3 Exact, case-insensitive matching (design D2): wildcard matches only itself, and a port is part of the host
- [x] 2.4 A single constant for the eight kit hosts, and `snippet(hosts, path)` rendering the entries to add with a placeholder ecosystem
- [x] 2.5 Tests for every scenario in `host-catalog` that concerns location, validation and matching (including `*`, `*.com`, `a*b.example.com`, trailing dot, alias, duplicate, symlink, oversize, wrong version, missing ecosystem, unknown risk)

## 3. Queue

- [x] 3.1 Add `hosts.denied` to `runstore.EVENTS`
- [x] 3.2 In `hosts.py`, a `record_denials(...)` that appends one JSON line per denied host to `hosts/pending.jsonl` with `safefs.append_text` (creating `hosts/` with `make_dir`), with `host`, `run_id`, `recipe_digest`, `reason`, `ts`; a failed write returns a note and never raises
- [x] 3.3 In `hosts.py`, `read_pending(store_root)` that aggregates per host (count, first, last, latest run), skips and counts bad lines, and a `render_pending` that removes control characters
- [x] 3.4 Tests for every scenario in `host-queue`, including two processes appending at once (use real processes or threads on a real file) and a symlinked queue file

## 4. The check and the guard

- [x] 4.1 `HostGate` in `hosts.py`, built from a `Run`: loads the catalog lazily (only when a window would open), approves or denies, records denials, logs `hosts.denied`, and returns the reason (`not-in-catalog`, `no-catalog`, `catalog-invalid`)
- [x] 4.2 `HostsNotApproved(RecipeError)` in `recipe.py` carrying the hosts, the reason, the catalog path and the rendered snippet
- [x] 4.3 `build_spec` takes a required `hosts` gate, checks the policy's hosts before anything else is built when there is a setup step, and marks the spec `hosts_checked`; update the three callers and discover's proof path
- [x] 4.4 Add `hosts_checked: bool = False` to `PrepareSpec`; `prepare()` raises `WindowNotAuthorised` (a `SandboxError`) before any copy or window when it would open a window for an unchecked spec
- [x] 4.5 `orchestrate.execute` catches `HostsNotApproved` before `RecipeError` and ends the run `ESCALATE(host-not-approved)` with the hosts, the reason and the catalog path; add the reason to the report and verdict label code
- [x] 4.6 Confirm `run_baseline` calls `build_spec` before it reads the cache, and add a test so that order cannot change
- [x] 4.7 Unit tests on `tests/fakesbx.py`: unlisted host means `allow_network` is never called and no VM is created; one unapproved host blocks the whole window; no catalog, invalid catalog; policy with no hosts or no setup step reads no catalog; baseline, gate, writer VM and discover proof all refuse; cached baseline is still denied; a spec built by hand is refused and a spec with no hosts still prepares

## 5. Discovery, doctor, init, CLI

- [x] 5.1 `discover/guards.py`: replace the `host in blob` rule with the catalog check, drop and name unapproved hosts, and say where the catalog goes when there is none; remove the default-host exemption; the guard takes the catalog as a parameter
- [x] 5.2 Flip the characterization test from 1.2 on purpose, and add the `check-discovery` scenarios (hostile source, default host not in the catalog, no catalog)
- [x] 5.3 `doctor`: catalog exists and parses, each unapproved policy host with the snippet, `multi-tenant` hosts in use with the limit, a group- or world-writable catalog warning, the eight kit hosts, and the closed-network probe coverage statement; no network and no VM
- [x] 5.4 `init` prints the catalog path and the entries its policy needs, and never writes under the store root's `hosts/` directory or `hosts.yaml`
- [x] 5.5 `harness hosts pending` in `cli.py` (a `hosts` subcommand with a `pending` action), read-only, exit 0 in all cases
- [x] 5.6 Tests for the `doctor`, `init` and `hosts pending` scenarios, including that `init` leaves an existing `hosts.yaml` byte-for-byte unchanged and creates none

## 6. Existing tests and docs

- [x] 6.1 Add one helper in `tests/` that builds a `PrepareSpec` marked as checked, and move the direct constructions found in 1.5 to it; the assertions on window mechanics stay as they are
- [x] 6.2 Add `docs/host-catalog-contract.md`: file location and format, matching rules, fail-closed behaviour, the queue, the kit hosts, what `init` and `doctor` print, and the results of 1.3 and 1.4
- [x] 6.3 Update `docs/policy-and-run-store-contract.md` and `docs/prd.md` with the `host-not-approved` reason, `docs/doctor-and-init-contract.md` with the catalog lines, and `docs/threat-model.md` and `docs/stories.md` (S13a status; "in the run store" now reads "under the store root")
- [x] 6.4 Update fixtures and docs examples that list hosts so they also ship a catalog (for example the `init` output and any sample `.harness.yaml`)

## 7. Verification with a real sandbox

- [x] 7.1 Real `sbx` integration test (pattern: `test_window_revoke_restart_closes_open_connections`): with a window open for an approved host, a host that is in neither the policy nor the catalog is blocked and appears in the policy log
- [x] 7.2 Real `sbx` integration test: a policy with an unapproved host ends `ESCALATE(host-not-approved)` and no VM with that window was ever created (no `sbx policy allow` call is made)
- [x] 7.3 Acceptance run on a real repository (a Go or Maven repo from the S10 set) with a deliberately incomplete catalog: the run ends naming exactly the missing host, the queue has that host, `harness hosts pending` lists it, and after adding the entry the same run proceeds. Record the commands and output in `docs/host-catalog-contract.md`
- [x] 7.4 Run the full test suite and compare it with the baseline from 1.1: the only differences are the tests this change adds or moves

## 8. Close-out

- [x] 8.1 Run `openspec validate s13a-host-catalog --strict` and fix anything it reports
- [x] 8.2 Confirm `s8-doctor-and-init` is archived before this change is applied, or record why it is not (design: `doctor` and `init` are specified here)
- [x] 8.3 Re-read the three non-goals (method restriction, learning, a command that writes the catalog) and confirm none leaked into the code
