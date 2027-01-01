## Why

Today the only thing that decides which hosts the install window opens for is `network.registries` in the repo's own policy. Whoever wrote that file at the base commit (a human, or the setup agent in S16) decides what the harness opens. There is no organisation-level control. The discover guard (`discover/guards.py`) keeps a proposed host when any source file names it, so a hostile repo can name its own host and have it kept. The S10 spike showed why this matters: a window on a multi-tenant host (`storage.googleapis.com`) accepted an arbitrary `PUT` while the source tree was in the VM.

The language-agnostic track (S10 to S18) gives a model more say over the recipe. Before that, the harness needs a control that a repo cannot edit: a catalog of approved hosts that lives outside every repo, and that fails closed. This is S13a in `docs/stories.md`. Method restriction (S13b) and host learning (S13c) are separate changes, by decision.

## What Changes

- Add a **host catalog**: a host-level file at `$HARNESS_HOME/hosts.yaml` (default `~/.harness/hosts.yaml`, the run store's convention). Each entry has a host (optionally with a port), an ecosystem label and an optional risk tag such as `multi-tenant`. It is strictly validated like the policy: unknown keys, duplicate hosts and malformed hosts are rejected. A repo's policy never names the catalog and the harness never reads it from a repo.
- **Fail closed.** `build_spec` (the one place that builds the environment for the baseline, the gate and the writer VM) checks every host in `network.registries` against the catalog before any VM exists. A host that is not approved raises `HostsNotApproved`, a kind of `RecipeError`, so every existing handler still stops the run. `allow_network` is never reached for an unapproved host.
- Add the escalation reason **`host-not-approved`**. `orchestrate.execute` runs the baseline first, so that is where a denial surfaces, and today it would be labelled `bad-policy`. That label means "the policy file cannot be read or fails validation", and the remedy is different here: the policy owner acts on the host-level catalog and the repo author cannot fix it. The report names each host and the catalog path. The gate and the writer VM already handle `RecipeError` (as `infra` and `WriterSetupError`); they can only see a denial if the catalog changes mid-run, and that stays an infra stop with the hosts named. With no catalog file, every host is unapproved: there is no fallback to "open what the policy lists".
- **Enforce at the window, not only at the spec.** `prepare()` refuses to open a window for a spec that was not checked against the catalog, so a future caller cannot skip the check.
- Add a **denied-host queue**: each denial appends one record (host, run id, recipe digest, reason, time) to `$HARNESS_HOME/hosts/pending.jsonl`, and the run log gets an event. `harness hosts pending` lists the hosts waiting for the policy owner, with a count and the first and last time each was seen. No server, no notification. The record leaves room for S13c to add why a host was needed.
- Replace the discover guard's `host in blob` rule with the catalog: a proposed host that is not in the catalog is dropped with a note that names it. A proposal never widens trust, so it carries only approved hosts.
- `harness doctor` reports the catalog statically: whether it exists, each policy host that is not approved (with the exact YAML entry to add and the file path), and the always-open **kit hosts** (`api.anthropic.com`, `claude.com`, `platform.claude.com`, `bridge.claudeusercontent.com`, `downloads.claude.ai`, `mcp-proxy.anthropic.com`, `deb.debian.org:80`, `dhi.io:80`), which cannot be edited. `multi-tenant` hosts in use are listed with the honest limit that the window is a mitigation, not a guarantee.
- `harness init` prints the catalog path and the entries its policy needs. It does not write the catalog: the catalog is organisation-owned, and a repo tool should not approve hosts.
- **BREAKING:** a policy that lists `network.registries` fails closed until the host is in the catalog. Existing setups need a catalog file. The error and `doctor` say exactly what to add. Unchanged: the policy key and format, the window mechanics (allow, run, revoke, restart, closed probe), the baseline cache key (the catalog decides what may open, not what the environment produced).

## Capabilities

### New Capabilities
- `host-catalog`: the catalog file, its location, validation and host matching; fail closed with no catalog; the check in `build_spec` and the guard in `prepare()`; the `doctor` report, including the kit hosts; what `init` prints.
- `host-queue`: the denied-host record, where it is stored, its fields, append safety under concurrent runs, and the `harness hosts pending` listing.

### Modified Capabilities
- `dependency-install`: the network window opens only for catalog-approved hosts; an unapproved host ends the run before any VM exists and names the host.
- `recipe-contract`: the environment spec is built with the catalog check, and `HostsNotApproved` is a `RecipeError`, so no caller can continue past it.
- `run-store`: `host-not-approved` is an escalation reason alongside `bad-policy`; `run.ended` and `report.md` name it and the hosts.
- `check-discovery`: a proposed host is kept only when it is in the catalog (replacing the "some source file names it" rule); a dropped host is named in a note.

## Impact

- Code: new `src/harness/hosts.py` (catalog loader and matcher, queue writer and reader); `src/harness/recipe.py` (`build_spec` check, `HostsNotApproved`); `src/harness/orchestrate.py` (the new reason, caught before `RecipeError`); the report and verdict label code for the reason; `src/harness/gate/prepare.py` (guard in `prepare()`, a field on `PrepareSpec`); `src/harness/discover/guards.py` (catalog rule replaces `host in blob`); `src/harness/cli.py` (`harness hosts pending`); `src/harness/doctor.py` (catalog and kit-host report); `src/harness/init_cmd.py` (prints the entries).
- Docs: new `docs/host-catalog-contract.md`; update `docs/prd.md` (escalation reasons), `docs/policy-and-run-store-contract.md`, `docs/doctor-and-init-contract.md`, `docs/stories.md` (S13a status, and the `init` wording decided here) and `docs/threat-model.md`.
- Tests:
  - First, a characterization test that the current discover guard keeps a host named only in a hostile source file. The change flips it on purpose.
  - Unit tests on the fake sandbox: an unlisted host ends the run `ESCALATE(host-not-approved)` naming the host, and `allow_network` is never called; no catalog means fail closed; the record is written; the catalog is strictly validated; the same behaviour in the baseline, the gate and the writer VM.
  - About 30 existing tests build `PrepareSpec(registries=...)` directly. They move to a small helper that marks the spec as checked, so they keep testing window mechanics.
  - Real `sbx` integration tests: a host that is not in the catalog is unreachable while a window is open for approved hosts.
  - One acceptance run on a real repo with a deliberately incomplete catalog: the run fails naming exactly the missing host. The result is recorded like `docs/s10-spike-findings.md`.
- Cost: no model tokens. One small file read per run.
- Depends on: `s8-doctor-and-init` for the `doctor` and `init` changes. Its specs are not yet in `openspec/specs`, so those two behaviours are specified under `host-catalog`, and the change should be archived before this one is applied.
- Out of scope, by decision: method restriction and the `revoke_network` L7 fix (S13b); host learning and proposals from install logs (S13c); the setup-VM secret scan (S16); what a model does with a hostile README (S15, S16); the proof record (S14); hosts used by the model injector (`injector.network_rule`), which is a host-side rule and not a registry window.
