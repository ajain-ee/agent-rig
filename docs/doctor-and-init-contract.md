# Doctor and init contract (from change `s8-doctor-and-init`)

What users and later stories can rely on. Code: `src/harness/repo_scan.py`, `doctor.py`, `init_cmd.py`; the inference fix is in `inference.py`.

## `harness doctor [--full] [--baseline]`
Prints what is missing before a run, in layers, cheapest first. Each line is `PASS`, `WARN`, `FAIL` or `SKIP` with a message, and a `fix:` line under every warning and failure. The last line is the next step. Exit 0 when nothing failed, 1 when anything failed, 2 for a usage error. It spends no model tokens and writes nothing to the repository.

| Layer | What runs |
|---|---|
| machine | the cheap checks of `harness setup` (`sbx`, daemon, virtualization, login, `deny-all`, leftover VMs, `gitleaks`, credential). `--full` adds the VM smoke test and the model canary, so it equals `setup`. |
| repo | static and free, read from the base commit (`HEAD`), see below |
| baseline (`--baseline`) | the real baseline in a VM, with the real cache. No injector, no writer, no model. Skipped (with the reason) when any earlier line fails, or when there are no checks. Creates a run folder (`task: harness doctor`, outcome `diagnosed`) holding `baseline.json` and a report of all lines. A following `harness run` reuses the cached baseline. |

### Repo findings (stable ids)
| Id | Fails or warns when | Fix |
|---|---|---|
| `git` | no repository or no commit (FAIL; only this line is shown) | `git init`, commit |
| `uncommitted` | `.harness.yaml`, a manifest, `uv.lock` or `AGENTS.md` differs from `HEAD` (WARN) | commit; a run reads the commit |
| `policy` | `.harness.yaml` is invalid (FAIL, errors listed); declared or absent are PASS | fix the keys |
| `checks` | none found (FAIL); inferred (WARN: exit-code evidence only, best case `PASS-WITH-FINDINGS`); inferred pytest with a lock that lacks pytest (WARN: the baseline will fail) | `harness init` |
| `evidence` | a declared check has no `reports.junit` (WARN) | add `--junitxml=$HARNESS_OUT/<id>.xml` and `reports: {junit: <id>.xml}` |
| `stack` | a check or install runs a tool the image lacks (FAIL), or one not in the table (WARN) | vendor the tool or wait for a bigger image |
| `install` | an install with no `network.registries` (WARN: it runs with the network closed) | add the registries |
| `lockfile` | `pyproject.toml` without `uv.lock` (WARN) | `uv lock`, commit |
| `sources` | git or path dependencies (WARN) | vendor under `vendor/` or declare the hosts |
| `structure` | submodules (skipped in the VM tree) or symlinks (plain links) (WARN) | vendor what the checks need |
| `briefing` | no `AGENTS.md` (WARN) | `harness init` or write one |
| `docker` | Docker files or `testcontainers` (PASS, with the hosts to declare) | add the Docker Hub hosts |
| `size` | the scan was cut short or a file was skipped (WARN) | findings may be incomplete |

### The sandbox image (`doctor.SANDBOX_TOOLS`, measured 2026-12-30, `sbx` v0.57.0)
Present: `python3`, `python`, `uv` 0.14.0, `pip`, `git`, `make`, `curl`, `wget`, `docker`, `jq`, `bash`, `sh`. Missing: `node`, `npm`, `npx`, `yarn`, `pnpm`, `go`, `java`, `mvn`, `gradle`, `cargo`, `rustc`, `ruby`, `gcc`, `cc`, and `gitleaks` (it runs on the host). `pytest` is not global; it comes from the project's install. A tool reached through `uv run` or `.venv/bin/` is judged as the project's own, not against the image. The command reader is a heuristic (split on `&&`, `||`, `;`, `|`; skip `VAR=x`, `env`, `time`).

## `harness init [--write]`
Reads the base commit and prints the readiness lines, then the proposal: `.harness.yaml` and an `AGENTS.md` skeleton, then the commit commands. With `--write` it creates the files in the working tree (mode 0644 before the umask), never overwrites, never follows a symlink, and never runs git. Exit 0 when a policy was proposed, 1 when none could be, 2 for an internal error (a proposal that fails its own validation is never shown or written).

Proposed only when the base commit has `pyproject.toml`, a regular-file `uv.lock` and **pytest in `uv.lock`** (the VM installs only what the lock names). Otherwise it says why: no lock (`uv lock`), pytest not in the lock, an unsupported stack, nothing to go on, or a policy already in the way (committed or in the working tree). The proposal:
```yaml
checks:
  - id: unit
    run: uv run --no-sync pytest -q --junitxml=$HARNESS_OUT/unit.xml
    reports: {junit: unit.xml}
install: uv sync --frozen
network:
  registries: [pypi.org, files.pythonhosted.org]
```
`$HARNESS_OUT` is `/tmp/harness-out` in the VM, outside `/work`, so no report file enters a patch. Git sources found in the lock or `pyproject.toml` appear as comments, never as hosts. `AGENTS.md` is proposed only when absent: a header comment, `# Project` (TODO), the exact check commands, the top-level directories with file counts (hidden and dependency directories left out), and `## Conventions` (TODO). It describes no code.

## `harness init --discover [--no-model] [--budget USD] [--write]` (from change `init-discover`)
Proposes a fuller `.harness.yaml` from what the repo already declares, proven in a VM. Plain `init` is unchanged (static, no VM, no tokens). Code: `src/harness/discover/` (`sources`, `classify`, `guards`, `proposal`, `proof`, `model`, `command`).

1. **Deterministic pass (free).** From the base commit only: `Justfile`/`justfile`, `Makefile`, `.github/workflows/*.yml|yaml` `run:` steps, `tox.ini` `commands`, `.pre-commit-config.yaml` (local hook `entry`; remote hooks are listed, not proposed). At most 20 files, 1 MiB each; whatever cannot be read becomes a note. Known tools map to stable ids: `pytest`→`unit` (adds `--junitxml=$HARNESS_OUT/unit.xml` and `reports`), `ruff`→`lint` (`ruff format`→`format`), `black`→`format`, `mypy`→`types`, `cog`→`docs`, `flake8`→`lint` and `pyright`→`types` (each only when `ruff` / `mypy` is not declared). `uv run X` and a bare tool become `uv run --no-sync X`. A candidate needs its package in `uv.lock` (`pytest`, `ruff`, `black`, `mypy`, `cogapp`, `flake8`, `pyright`); pipes, `||`, `--with`, CI expressions and unknown tools are listed as "not proposed" with the reason. The first command for an id wins; a different command for a taken id is listed.
2. **Proof.** When the machine layer passes, the real baseline runs in a VM (`doctor`'s code path) and each check is classified: `ok`, `already-failing` (kept, warned), `cannot-run` (exit 126/127, timeout, VM died; written commented out with the reason), `no-tests` (zero tests in the junit report; dropped with a note), `too-fast` (exit 0 in under 1 s with no report; kept, warned). A check the engine cannot use is named in its message, becomes `cannot-run`, and the baseline runs again without it. If the machine layer fails, `--no-model` still prints the proposal and says the baseline was not run; without `--no-model` it stops before any VM. The run folder has outcome `diagnosed`.
3. **Model pass (unless `--no-model`).** One Claude session (`WRITER_MODEL`, `--setting-sources ""`, 30 turns, `--budget` default $1, estimated) in a writer VM with the injector. The briefing carries the rules, one example, the candidates and not-proposed items, and the fenced `AGENTS.md`/`CLAUDE.md`/`README.md` text. It writes `/tmp/harness-proposal/harness.yaml` (64 KiB cap) and, only when `AGENTS.md` is absent, `AGENTS.md` (16 KiB cap). The host reads them with `copy_out_file`, parses with the safe loader, applies the guards and proves the result. Up to two retries resume the session with a message built from host facts only; a retry needs at least the minimum session budget left. If no valid proposal comes back, the deterministic one is used.
4. **Guards.** Only `checks`, `install`, `network.registries`, `root` (`.` only); a check has only `id`, `run`, `reports`; at most 8 checks. Rejected: `true`, `:`, `exit 0`, `echo` only, `|| true`, `; true`. Kept with a warning: `-k`, `--deselect`, `--ignore`, `--ignore-glob`, `--lf`, `-x` in a pytest command. A registry host not in the defaults and not named in a source file is dropped with a note; an `install` other than `uv sync --frozen` is refused unless a source file contains it.

Output: the proposal text is rendered by the host (header with the commit, one comment per check with source, evidence and baseline result, commented-out checks, a "Not proposed" list), parsed back through the real policy parser and guards, then printed with a summary table, the cost and the run folder. `--write` creates files in the working tree, never overwrites, never runs git. `AGENTS.md` is proposed only when absent. Exit 0 with at least one live check; 1 when none could be proposed or `.harness.yaml` already exists; 2 for a usage error (`--budget`) or an invalid proposal (never shown or written).

Limits: Python and `uv` only; no `sensors`, `protected`, `generated`, `may_change`, `paths`; no update of an existing policy; `cannot-run` is judged from the exit code and engine messages only (no stderr is kept in the baseline cache), so a tool that fails for another reason looks like `already-failing`. The $1 default is a guess. Trials: `simonw/llm` found all four hand-written checks plus `unit` for $0.09 in under 4 minutes; a repo with no Justfile or CI got one `unit` check and an `AGENTS.md` for $0.05 (see `openspec/changes/init-discover/tasks.md`).

## The inference fix
Before this change a plain `pyproject.toml` + `uv.lock` project (no `.harness.yaml`) ended `ESCALATE(infra)` at the baseline: the inferred `uv sync --frozen` carried no `network.registries`, so the install window never opened and `files.pythonhosted.org` returned 403 under `deny-all` (found by a real run, 2026-12-30). An inferred install now carries `pypi.org` and `files.pythonhosted.org`. The policy hash and the baseline cache key are unchanged. Checked on a real VM: `doctor --baseline` on `tests/fixtures/uvproj` passes in about 20 seconds.

## Repo scan (`repo_scan.scan`)
Reads `HEAD` only (tree listing, then file contents), never the working tree, except `git status` for the few files that matter. Bounds: 200,000 tree entries, 1 MiB per file, 50 file reads; every skip is a note. Repository text is printed through `printable` (control characters become `?`) and credentials in git URLs are removed. Nothing from the repository is executed.

## Known limits
- Python and `uv` only. A repo using another stack gets `stack` and `init` refusals, not help.
- Text detection is heuristic (pytest, git sources, Docker). It can only add a warning or decline to propose; it never invents a policy key.
- `doctor --baseline` proves the install and the checks on the base commit, not that the checks would catch a fault. Grading the checks (mutation, spot-checks) is not built.
- `init` proposes one check (`unit`) and no `protected`, `generated`, `paths`, `sensors` or `may_change`; defaults apply.
- A `root:` other than `.` is read by `doctor`, but `init` proposes root `.` only.
- Not run on a repository other than this one and the fixture yet (task 8.3).

## Host catalog lines (S13a)

`doctor` adds a `catalog:` section from files only (no network, no VM): `catalog` (exists and parses; WARN when missing
or invalid while the policy lists hosts), `permissions` (WARN when group/world-writable), `hosts` (each unapproved
policy host with the entries to add), `multi-tenant` (hosts in use; the window is a mitigation, not a guarantee),
`kit hosts` (the eight always-open hosts) and `probe` (the closed-network probe covers the opened hosts, not the kit
hosts). `init` prints the catalog path and the entries its policy needs; it never writes `hosts.yaml` or `hosts/`.
See `docs/host-catalog-contract.md`.
