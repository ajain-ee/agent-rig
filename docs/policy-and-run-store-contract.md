# Policy and run store contract (from change `s1-policy-and-run-store`)

What later stories can rely on. Code: `src/harness/{cli,policy,inference,runstore,safefs,gitutil}.py`.

## Starting a run
`harness run "<task>" [--may-change GLOB]...` (exit 0 started, 1 escalated, 2 usage or store error).
`cli.run_command` records the base SHA (`git rev-parse HEAD`), makes the run folder, loads policy, and ends the run.
In S1 a successful run ends with outcome `started` and no verdict; S3 to S7 replace that ending.

## Policy (`harness.policy`)
- `load_policy(repo, base_sha, task_may_change) -> PolicyLoad` with `kind` of `absent`, `declared` or `invalid`.
- `infer_checks(repo, base_sha, task_may_change) -> Policy | None` (only when kind is `absent`).
- `Policy`: `source` (declared or inferred), `sha256`, `checks`, `install`, `root`, `network_registries`, `protected`, `generated`, `may_change`, plus validated but unused keys `sandbox`, `paths`, `sensors`. S5 acts on `checks`, `may_change`, `install`, `root`, `network_registries`, `protected`, `generated`.
- `recipe` (S12, `docs/recipe-contract.md`): `setup` (script path, read from the base commit, added to `protected` and locked against `may_change`), `window_inputs`, `fingerprint` (at most 8), `notes` (at most 2,000 characters). `install` and `recipe.setup` together are an error; the policy hash covers the YAML bytes, the recipe digest covers the script bytes.
- `install`: one command string, run whole inside the network window (so it may also `docker pull`). `root`: relative project directory, default `.`, no `..`, no absolute path; the whole repo is still copied into the VM. `network.registries` entries must be plain `host[:port]` (they are passed to `sbx policy allow`).
- Per-check `stability: {min_runs, max_runs, unstable_threshold}` (defaults 2, 3, 0.20; both run counts at least 2, `max_runs` at most 5, `min_runs` not above `max_runs`, threshold 0 to 1) is carried on `CheckSpec.stability`. The policy hash covers the policy bytes, so it covers these keys.
- `PolicyCheck`: `spec` (the S2 `CheckSpec`), `run`, `run_subset`, `source`. `spec.may_change` is already merged from repo, task and check.
- Policy and manifests are read from the base commit. The working tree is never a source of policy.
- Unknown keys at any level, duplicate keys, aliases, anchors and explicit tags are errors. `reports.coverage` must be a plain file name. `reports.junit` is a plain file name (in `$HARNESS_OUT`) or a list of glob patterns relative to the project root; a pattern may not start with `/`, contain `..` or a backslash, name a directory, or match a protected path (the default list plus `protected`). Check ids match `[A-Za-z0-9][A-Za-z0-9_.-]*`.
- YAML 1.1 reads `off` and `on` as booleans; `sensors.mutation` and `sensors.semgrep` are normalised back to `"off"` / `"on"`.
- **Policy hash:** sha256 of the exact bytes from `git show`. Inferred policies hash the `id<TAB>command` lines. S5 includes it in the baseline cache key.

## Inferred checks
Fixed table in `inference.INFERENCE_TABLE`. They have no reports and no `run_subset`, so S2 compares them by exit code only.
When `pyproject.toml` and a regular-file `uv.lock` exist at base, the inferred policy has `install: uv sync --frozen`, `network.registries` of `pypi.org` and `files.pythonhosted.org` (without them the install window never opens and the install gets a 403 under `deny-all`; found by a real run on 2026-12-30, fixed in `s8-doctor-and-init`) and the pytest check is `uv run --no-sync pytest -q` (the network is closed after the install, and plain `uv run` would re-sync). Without a lockfile: no install, `uv run pytest -q`. A lockfile that needs private sources fails the baseline install, so such a repo needs a declared `install`. Inference always uses `root: .`.

## Escalation reasons added or used by S1
`no-checks` (nothing inferable, or `checks: []`), **`unstable-check`** (S11: too many baseline tests flip between identical runs) and **`host-not-approved`** (S13a: a policy host is not in the host catalog at `$HARNESS_HOME/hosts.yaml`; see `docs/host-catalog-contract.md`) and **`bad-policy`** (new; policy exists but is unreadable or invalid).

## Run store
Root: `$HARNESS_HOME` or `~/.harness`. Folder: `<root>/runs/<id>/`, mode 0700; files 0600.
- Run ID: `YYYYMMDDTHHMMSSZ-<8 hex>`, host generated, sortable.
- `run.jsonl`: append-only, one JSON object per line with `ts` and `event`. S1 events: `run.started`, `policy.notice`, `policy.loaded`, `policy.invalid`, `run.ended`. Later stories add events to `runstore.EVENTS`.
- `report.md`: an S1 **stub** (verdict, task, base SHA, policy, checks, errors, notes). S7 owns the final layout and must keep this information.
- `Run.end(ReportData)` logs `run.ended` and writes the report once.

## Host file safety (`harness.safefs`)
`make_dir`, `write_new`, `append_text` and `safe_path` refuse absolute paths, `..`, and any symlink below the root (including the target). Creation is exclusive where it matters. S5 (patch handling) and S7 (branch builder) should use it for host writes.

## Known limits
- Base-commit read failures other than a missing file end the run as `bad-policy`.
- `fsync` is not used on `run.jsonl`; each line is flushed.
- Dirty working tree handling beyond the policy notice is not decided (see design open questions).
