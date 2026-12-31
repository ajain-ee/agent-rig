## Context

Today the only readiness tool is `harness setup` (machine: `sbx`, login, `deny-all`, smoke test, leftovers, `gitleaks`, credential, model canary). Whether a *repo* is usable is discovered by `harness run`: `load_policy` or `infer_checks`, then the baseline in a VM. The PRD also planned `harness init` (propose `.harness.yaml`, an `AGENTS.md` map, a readiness report) and `harness doctor` (grade whether the checks would catch a fault, with mutation tools). The second is expensive and belongs later; the user-visible gap now is "what is missing before I run?" and "give me the files to fix it".

**Probe, 2026-12-30 (`sbx` v0.57.0, real VM).** A tiny project with `pyproject.toml` (one dependency, a `dev` group with pytest) and a committed `uv.lock`, no `.harness.yaml`, run through `harness run "add a function" --budget 1`:

```
policy.loaded (inferred: install `uv sync --frozen`, check `uv run --no-sync pytest -q`)
baseline.started -> sandbox created -> install exited 2:
  error: Failed to download `pluggy==1.7.0` ... HTTP status client error (403 Forbidden)
  for https://files.pythonhosted.org/...   hosts blocked by the sandbox network policy: files.pythonhosted.org
-> sandbox destroyed -> ESCALATE(infra)        (1m 27s, no model tokens, no VM left behind)
```
Cause: `prepare` opens the network window only when `spec.registries` is non-empty; `infer_checks` never sets `network_registries`. Declared policies avoid it by listing `network.registries` (every integration test does). So the documented "simplest start" does not work, and `ESCALATE(infra)` with the blocked host is the only clue. The S7 report rendered correctly for this escalation (findings, no branch, cost zero).

Reusable parts: `inference.INFERENCE_TABLE`, `policy.load_policy` / `validate_policy` / `parse_yaml`, `gitutil`, `sandbox.setup` (`SetupContext`, `run_checks`, `Status`, `CheckResult`, `render`), `gate.baseline.run_baseline` with `BaselineCache`, `gate.paths` (protected and lockfile lists), `runstore`.

## Goals / Non-Goals

**Goals:**
- One command that lists, in order and with a fix for each line, everything that stops a run from working on this machine and in this repo, without spending model tokens.
- One command that writes the proposal a human commits, restricted to what it can prove, and checked by the same parser the harness uses.
- The probe's failure fixed at its root and detected in advance.
- The two commands share one reader of the repo, so they cannot disagree.

**Non-Goals:**
- Grading whether the checks catch faults (mutation, spot-checks), `--json`, other languages, `report`/`runs`/`gc`/`sync`, `--pr`.
- Running git for the user (`init` never commits or stages).
- Changing what `setup` does.

## Decisions

### D1. One change, two commands, one scanner (*Decided*)
`doctor` and `init` need the same facts (manifests, lockfile, test evidence, structure, existing policy). A single `repo_scan` returns a plain facts object; `doctor` turns facts into findings and `init` turns facts into a proposal, so a finding "no per-test reports" and the proposal that adds them come from one detection. Built and tested once.
*Alternative:* two changes, `doctor` first. Rejected: the scanner would be built for `doctor`, then reshaped for `init`.

### D2. The scanner reads the base commit (*Decided*)
Everything comes from `HEAD` as `run` does (`git ls-tree -r -z --full-tree HEAD`, `git show HEAD:<path>`), never the working tree, so what `doctor` says is what a run will see. Bounds: the tree listing stops at 200,000 entries (a finding says so), a manifest or `uv.lock` larger than 1 MiB is not read (a finding says so), at most 50 files are read. The only working-tree read is `uncommitted` (D5, R2): `git status --porcelain -z -- <paths>` for the few files that matter, because "I edited it but did not commit" is the commonest trap (a run notes a differing `.harness.yaml` but says nothing about a manifest or `AGENTS.md`).

### D3. Output and exit code reuse `setup`'s model (*Decided*)
Each line is a `CheckResult` (status `pass`, `warn`, `fail`, `skip`; message; fix hint) under a section (`machine`, `repo`, `baseline`), rendered by the same function style as `setup`. Exit 0 when nothing failed, 1 when anything failed, 2 for a usage error. A final line says the next step: all clear, or the first failing fix, or "run `harness init`" when the only gap is the inferred level. `warn` means a run can proceed but weaker; `fail` means a run will end in an escalation or cannot start.

### D4. Machine layer: the cheap subset of `setup` (*Decided*)
`register(name, requires, cheap=True)` marks checks; `smoke` and `model-canary` are `cheap=False` (a VM and a model call). `doctor` runs the cheap ones, `doctor --full` runs the whole registry, which is what `setup` runs. This keeps `doctor` fast and free by default while `setup` stays the full one-time check. A skipped dependency chain behaves as in `run_checks`.

### D5. Repo findings (*Decided*; severities are judgements)
| Id | Trigger (from the base commit unless noted) | Status | Fix hint |
|---|---|---|---|
| `git` | no repository or no commit | fail | `git init`, commit |
| `uncommitted` | working tree differs from `HEAD` in `.harness.yaml`, a manifest, `uv.lock`, `AGENTS.md` | warn | commit it; a run reads the commit only |
| `policy` | `.harness.yaml` invalid (errors listed) / declared / absent | fail / pass / info | fix the listed keys; `harness init` |
| `checks` | no checks (`ESCALATE(no-checks)`) / inferred / declared | fail / warn / pass | `harness init`; inferred means exit-code evidence only; an inferred pytest check with a `uv.lock` that lacks pytest also warns (the install will not provide it) |
| `evidence` | a declared check without `reports.junit` | warn | add `--junitxml=$HARNESS_OUT/<id>.xml` and `reports: {junit: <id>.xml}`; without per-test reports a run can be at best `PASS-WITH-FINDINGS` |
| `stack` | a check command's tool is known missing in the sandbox image (node family, `go`, `java`, `mvn`, `gradle`, `cargo`, `rustc`, `ruby`, `gcc`) / not in the table | fail / warn | the image lacks the tool; vendor it into the install or wait for a bigger image |
| `install` | an install command with no `network.registries` | warn | add the registries; the window opens only for listed hosts, the network is closed afterwards |
| `lockfile` | `pyproject.toml` without `uv.lock` | warn | `uv lock`, commit; without it there is no install and `uv run` would sync on a closed network |
| `sources` | git or path sources in `pyproject.toml` (`[tool.uv.sources]`, `git+`) or git sources in `uv.lock` | warn | a private repo cannot be cloned in the VM; vendor it under `vendor/` (protected) or declare registries/hosts it needs |
| `structure` | submodules (`.gitmodules`, commit entries) / symlinks in the tree | warn | submodules are skipped and symlinks materialised as links in the VM tree |
| `briefing` | no `AGENTS.md` at base | warn | the agent gets the task and nothing else; `harness init` writes a skeleton |
| `docker` | `Dockerfile`, compose file, or a `testcontainers` dependency | info | image pulls need four Docker Hub hosts in `network.registries` |
| `size` | tree listing truncated, or a manifest not read | warn | says what was skipped |

Identifiers are stable (tests and docs name them). `info` lines are printed as `pass` with a note, so the status set stays small.

### D6. Which tools the sandbox image has (*Decided, measured 2026-12-30*)
`SANDBOX_TOOLS` in one module maps a tool name to `present` or `missing`; a tool not in the table is `unknown`. Measured in a throwaway `claude`-image VM (Debian, Python 3.14.11, uv 0.14.0, git 2.47.3, GNU Make 4.4.1): **present** `python3`, `python`, `uv`, `pip`, `git`, `make`, `curl`, `wget`, `docker`, `jq`, `bash`, `sh`; **missing** `node`, `npm`, `npx`, `yarn`, `pnpm`, `go`, `java`, `mvn`, `gradle`, `cargo`, `rustc`, `ruby`, `gcc`, `cc`, `gitleaks`; `pytest` is not global (it comes from the project's install). So the inferred `go-test` and `mvn-test` checks cannot run either. The `stack` finding reads the first word of each check command (after `env VAR=` prefixes and `uv run`/`.venv/bin/` wrappers). When a bigger image arrives the table changes, nothing else.

### D7. `doctor --baseline` is a real baseline run (*Decided*)
It needs the machine layer to have passed and no repo `fail` that would stop a run, then does what `harness run` does up to the writer: policy, `run_baseline` with the real cache, in a VM, with no injector and no model. It creates a run folder (`runs/<id>/`, task `harness doctor`) so events and `baseline.json` are kept, and ends it with outcome `diagnosed` and a report listing the doctor findings. Because the baseline cache key is the same, a following `harness run` reuses it (`baseline.cached`). Results become lines: `install` (pass, or fail with the install excerpt and blocked hosts), one line per check (exit status, duration, evidence quality `per-test`/`exit-only`/`none`), `already failing` (warn: how many tests fail at base; a gate compares against them), and `cache` ("a following run reuses this baseline"). `BaselineInfra` is a fail with its message. Costs a VM and minutes, so it is opt-in.

### D8. Fix the root cause in inference (*Decided*)
`INFERENCE_TABLE` rules gain `registries: tuple[str, ...]`; the pyproject rule sets `("pypi.org", "files.pythonhosted.org")`, used only when the inferred install is used (a lockfile exists). `infer_checks` puts them in `Policy.network_registries`. The inferred policy hash still covers the id and command lines, so it does not change; the baseline cache key is unchanged too (a failed baseline is never cached, so no stale entry can hide the fix). Spec: modified `check-inference` requirement "Inferred install step".
*Alternative:* leave inference alone and let `init` fix it. Rejected: the failure is in the harness's own default and every inferred uv project hits it.

### D9. `init` proposes only what it can prove (*Decided*)
Supported: a base commit with `pyproject.toml`, a regular-file `uv.lock` and **`pytest` in `uv.lock`**. That is the proof: the VM installs only what the lock file names (`uv sync --frozen`), so `uv run --no-sync pytest` can run only if pytest is in it. Other signs (`[tool.pytest]`, `pytest.ini`, `conftest.py`, test files, pytest in the `pyproject` dependencies) are collected as supporting evidence and shown, but they do not make a proposal possible on their own (a project that lists pytest but has not re-locked would fail the baseline). Anything else gets a reason and no file, exit 1: no `uv.lock` ("run `uv lock` and commit it"); no pytest evidence; a node, Go or Java manifest only ("the sandbox image cannot run it yet", D6). The proposed `.harness.yaml`:

```yaml
# Proposed by `harness init` from pyproject.toml, uv.lock and the pytest evidence below. Review it, then commit it.
checks:
  - id: unit
    run: uv run --no-sync pytest -q --junitxml=$HARNESS_OUT/unit.xml
    reports: {junit: unit.xml}
install: uv sync --frozen
network:
  registries: [pypi.org, files.pythonhosted.org]
```
Reports go to `$HARNESS_OUT`, which is `/tmp/harness-out` in the VM (`gate/checks.py`: the runner creates it and `copy_out_file` reads `reports.junit` from it), outside `/work`, so no stray file enters a writer's patch (confirmed, task 1.3). The check id and report name are fixed (`unit`). Sources found by `sources` (git dependencies) are listed as a comment block under `network:`, never turned into hosts (a guess is worse than a comment). Each proposed key carries a comment saying where it came from. Nothing else is proposed: no `protected`, `generated`, `paths`, `sensors` (defaults apply).
Validation: the text is parsed with `parse_yaml` and `validate_policy`; a proposal that does not validate is a bug and is never printed or written.

### D10. `AGENTS.md` skeleton is factual (*Decided*)
Created only when `AGENTS.md` is absent at base and in the working tree. Sections: a header comment stating it was proposed from the commit; **Project** (`TODO: ...`); **Checks the harness runs** (the proposed commands, exact); **Layout** (top-level directories from the tree, hidden and dependency directories left out, each with a file count; and the manifest and test directories found); **Conventions** (`TODO: ...`). No prose is invented about what the code does. The file is quoted into the agent's briefing as data, so it contains only paths and commands.

### D11. Printing, writing, never overwriting, never running git (*Decided*)
`harness init` prints the readiness summary (the repo layer of `doctor`, as found), then each proposed file with its path, then the next steps. `--write` creates the files in the working tree. It refuses to touch an existing file (no `--force`): if `.harness.yaml` exists at base or in the working tree it says to run `doctor`, and an existing `AGENTS.md` is skipped with a note while `.harness.yaml` is still written. It never runs `git add` or `git commit`; it prints the exact commands, because the harness reads policy from the commit and a file that is only in the working tree changes nothing. Writes go through `safefs` (no symlinks, exclusive create).
*Alternative:* write by default. Rejected: the PRD says everything generated is a proposal.

### D12. Where the code lives (*Decided*)
`repo_scan.py` (facts), `doctor.py` (findings, layers, baseline, rendering), `init_cmd.py` (proposal and writing; `init` shadows a Python keyword only as a module name, hence the suffix). `gitutil.list_tree(repo, sha, limit)` and `gitutil.status_paths(repo, paths)` are the only new git calls. The CLI adds subcommands `doctor [--full] [--baseline]` and `init [--write]`.

### D13. Seams for testing (*Decided*)
`repo_scan` runs on temporary git repos built from dicts of files (`conftest.make_repo`). `doctor` takes the same injectable `SetupContext` as `setup` (fake runner, fake `which`, fake token), and the baseline takes the adapter like `run_baseline` does (`tests/fakesbx.py`). `init` is tested with golden proposals, parsed back through the real policy parser, and with a round trip: scan → propose → commit into the temp repo → `doctor` finds `policy` declared and `evidence` clean. One opt-in test (`HARNESS_SBX_TESTS=1`) runs `doctor --baseline` on the probe's tiny uv project before and after D8.

## Risks / Trade-offs

- **The sandbox tool table is a snapshot of one image** → it is a single table; a tool not listed only warns; re-measure when `sbx` or the image changes.
- **Text detection is heuristic** (pytest evidence, private git sources, Docker) → every heuristic only adds a `warn`/`info` line or declines to propose; it never fails a run and never invents a key. False negatives surface at the baseline.
- **A proposal can still be wrong** (a test needs a service, extra flags, a `src` layout quirk) → `doctor --baseline` is the check, and `init` says so in its next steps.
- **`PASS` strictness meets `init`**: proposed checks produce per-test reports, so a repo that follows `init` can reach a bare `PASS`; a repo that stays inferred cannot. `doctor` says so on `evidence`.
- **`doctor --baseline` costs minutes and a VM** → opt-in, and it warms the cache that the next run would have paid for.
- **Fixing inference changes behaviour for existing users** (the window now opens for inferred uv installs) → intended; the hosts are the same two every declared Python policy in the tests lists.
- **`init` reads the commit, not the working tree** → it can propose a file the user already half-wrote; it says it read `HEAD` and refuses to overwrite.

## Real-use results (tasks 8.1 to 8.3, 2026-12-30)

- **Fixture, full loop** (`tests/fixtures/uvproj`, no policy): `harness init --write`, commit, `harness doctor --baseline` (install `uv sync --frozen` succeeded, 1 test passed, per-test evidence, about 20 s, no VM left), then `harness run "Add a function double(n) ... and a test" --budget 2`: **`PASS` in 56 s**, `baseline.cached` (reused from the doctor run), branch `harness/add-a-function-double-n-to-src-uvproj-in` with one `harness <harness@localhost>` commit on the base, tree equal to the gated one, working tree untouched, cost about $0.09 (estimated), findings `build-config-changed` (the agent added `pythonpath = ["src"]` to `pyproject.toml`) and `secret-scan-unavailable`, both minor. This is also the first end-to-end run of S6 and S7 together on a real VM and model.
- **This repository:** `doctor` shows inferred checks and no `AGENTS.md`; `init` proposes both files (pytest is in the lock).
- **Four other local repositories** (print mode only): two uv projects got the same proposal; two with no manifest got `no checks found` and `nothing to propose from`; one Node project got `stack` FAIL (`npm` is not in the image) and a refusal. No false positive found. The sample is small and Python-heavy.
- **Rough edges:** `init` prints the readiness lines before its proposal, so the repo's own hint "run `harness init`" appears inside `harness init`'s output. The `network` section of a real report lists `dhi.io:80` and `deb.debian.org:80` (image housekeeping); it is noise, not a finding.

## Migration Plan

Additive except D8 (inferred policies now carry registries) and the `cheap` flag on setup checks (no behaviour change). Rollback: remove the three modules and CLI subcommands, revert the inference rule's `registries` and the `cheap` argument; a `diagnosed` run folder stays readable.

## Open Questions

1. ~~**What is in the sandbox image?**~~ Measured (task 1.1, D6). `gitleaks` is not in the image; it runs on the host.
2. **Is a per-run `unit.xml` name collision possible** with a project that also writes `unit.xml`? The report goes under `$HARNESS_OUT`, so no; confirmed by the existing integration tests, re-checked in task 8.
3. **Should `doctor` offer `--fix` that calls `init`?** Not now; `init` is separate and explicit.
4. **How should multi-root repos work** (`root:` other than `.`)? `init` proposes root `.` only; `doctor` reads an existing policy's `root` for lockfile and manifest checks.
