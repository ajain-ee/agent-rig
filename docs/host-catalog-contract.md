# Host catalog contract (S13a)

Specs: `openspec/changes/s13a-host-catalog`. Code: `src/harness/hosts.py`.

## File and location

`$HARNESS_HOME/hosts.yaml` (default `~/.harness/hosts.yaml`), read with the policy's strict YAML loader (no aliases, no
duplicate keys), never through a symlink, at most 64 KiB. No repository file, policy key or argument names it.

```yaml
version: 1
hosts:
  - host: pypi.org
    ecosystem: python
  - host: storage.googleapis.com
    ecosystem: go
    risk: multi-tenant
```

Unknown keys are rejected. A host is lowercase `name` or `name:port`, no trailing dot. A wildcard is only a leading `*.`
plus at least two labels. `*`, `*.com` and `a*b.example.com` are rejected. Duplicates (case-insensitive) are rejected.
`ecosystem` is a lowercase label; `risk` is `multi-tenant`.

## Matching

Exact and case-insensitive. A wildcard entry approves only the same wildcard string. A port is part of the host.

## Fail closed

`recipe.build_spec` checks the policy's hosts (only when there are hosts and a setup step) before anything else is
built, so `allow_network` is never reached for an unapproved host, on the baseline, the gate, the writer VM and
discover's proof. A missing, unreadable or invalid catalog approves nothing. `PrepareSpec.hosts_checked` is set only by
`build_spec`; `prepare()` raises `WindowNotAuthorised` for an unchecked spec that would open a window. The run ends
`ESCALATE(host-not-approved)` naming the hosts, the catalog path and the entries to add. The catalog is not in the
baseline cache key; a cached baseline is still denied, because `run_baseline` builds the spec first.

## Queue

Each denied host appends one JSON line (`host`, `run_id`, `recipe_digest`, `reason`, `ts`) to
`$HARNESS_HOME/hosts/pending.jsonl` (0600, no symlink, single `O_APPEND` write) and the run log gets `hosts.denied`.
A failed write adds a note and never changes the outcome. `harness hosts pending` lists hosts (count, first, last,
latest run), read-only, exit 0. The queue never approves anything and no command copies it into the catalog.

## Kit hosts

`api.anthropic.com`, `claude.com`, `platform.claude.com`, `bridge.claudeusercontent.com`, `downloads.claude.ai`,
`mcp-proxy.anthropic.com`, `deb.debian.org:80`, `dhi.io:80` (constant `hosts.KIT_HOSTS`). The catalog cannot change
them. The closed-network probe covers the opened hosts, not these.

## doctor and init

`harness doctor` (files only, no network, no VM) reports the catalog, each unapproved policy host with the entries to
add, `multi-tenant` hosts in use (the window is a mitigation, not a guarantee), a group/world-writable catalog, the kit
hosts and the probe coverage. `harness init` prints the path and the entries its policy needs and never writes
`hosts.yaml` or `hosts/`.

## Live checks

- Baseline (task 1.1): 1243 passed, 55 skipped before the change.
- 1.4, 2027-01-01, sbx on this machine: `sbx policy ls` lists only `default-deny-all` and `local-policy` (no per-host
  network rule list), so drift in the kit host list **cannot** be detected by a test from it. The list stays documented
  with the S10 date.
- 1.3, 2027-01-01, sbx v0.57.0, `curl` from a VM with a single allow rule (HTTP status; 000 = no connection):
  - `pypi.org` (portless): `https://pypi.org` 200, `https://pypi.org:8443` 000, `http://pypi.org` 403. Portless opens 443 only.
  - `pypi.org:443`: same as portless. `pypi.org:80`: neither 443 nor 80 worked in this probe (both 403).
  - `*.pythonhosted.org`: `files.pythonhosted.org` reached (404 from the server); `pythonhosted.org` (the apex) 403.
    A wildcard covers subdomains, not the apex.
  - `*` is refused by `sbx` itself (`use "**" to match all hosts`), while the policy grammar accepts it. The catalog rejects it.
  Exact matching (D2) is unaffected; a later coverage rule can rely on: portless = 443, port is distinct, wildcard = subdomains only.
- 7.1 and 7.2: `tests/test_host_catalog_sbx.py` (opt in, `HARNESS_SBX_TESTS=1`). A host in neither the policy nor the
  catalog is blocked and in the policy log while a window is open; a policy with an unapproved host ends
  `ESCALATE(host-not-approved)` with no `create` and no `policy allow` call.
- 7.3 acceptance, 2027-01-01, real Go repo (`/private/tmp/s11-go-demo`: gotestsum, six hosts), catalog with five of the six
  (`storage.googleapis.com` missing), `HARNESS_HOME=/tmp/s13a-acc/home`:
  - `harness doctor`: `WARN hosts not approved: storage.googleapis.com; a run would end ESCALATE(host-not-approved)` with the entry to add.
  - `harness run "acceptance"`: `run 20270101T173819Z-97497529: ESCALATE(host-not-approved)`; the report names exactly
    `storage.googleapis.com` and the catalog path; no VM was created.
  - `hosts/pending.jsonl` holds that one host (`reason: not-in-catalog`); `harness hosts pending` lists it (`denied 1x`).
  - After adding `{host: storage.googleapis.com, ecosystem: go, risk: multi-tenant}` the same policy proceeds: the
    baseline (`run_baseline`, real VM, Go installed in the window) passed with 46 tests, and no new queue line was added.
    The writer phase of `harness run` was not exercised (no model credential is stored on this machine, and it would spend tokens).
