## Context
The S8 `init` is static: it reads the base commit and proposes one pytest check. Nothing is run, and no model is used.

Evidence from the 2026-12-31 trial on `simonw/llm` (run `20261231T071442Z-8fae4f49`): the agent added `llm aliases export/import`, and the gate was green (`PASS`). On the agent's branch, `black`, `ruff` and `mypy` pass, but `cog --check` fails, because `docs/help.md` was not regenerated. The repo's `Justfile` lists exactly these four lint steps. The harness only ran `unit`.

What exists and is reused:
- `repo_scan.scan` (facts from the base commit), `init_cmd.validate` (round-trip through the real policy parser).
- `gate.baseline.run_baseline` (real baseline in a VM, cached by policy hash).
- `injector.model_injector`, `writer.vm.writer_vm`, `writer.session.run_session` (Claude in a VM, `--setting-sources ""`, budget cap, turn cap).
- `sandbox.base` `copy_out_file`, `gate.prepare` (install window, revoke, restart).
- `writer/teaching.py` pattern: feedback to the model is built from host-computed facts only.

Constraints from the architecture: policy is read from the base commit; agents propose and the gate decides; everything generated is a proposal a human commits; checks run with the network closed; the VM installs only what `uv.lock` names; the image has `python3`, `uv`, `git`, `make`, `curl`, `docker` and `jq`, but no node, go, java, cargo, ruby or gcc.

## Goals / Non-Goals
**Goals:**
- A developer runs one command and gets a `.harness.yaml` with the repo's own lint, type, docs and test steps, each explained by a comment, each proven to run in the sandbox.
- The deterministic part works without a model and without cost.
- The model can only add proposals; it never decides what is trusted. The harness runs and judges the baseline.
- A proposal never widens trust: no `protected`, `may_change`, `paths`, `sensors` or `sandbox` keys.

**Non-Goals:**
- Choosing sensors, models or budgets (see `docs/improvements.md` F3, F4).
- Grading whether a check catches faults (`doctor --grade`).
- Languages other than Python with `uv`.
- Updating an existing `.harness.yaml`, or keeping it in sync as the repo changes.
- Auto-commit.

## Decisions
### D1. A flag on `init`, not a new command (*Proposed*)
`harness init --discover` extends S8's `init`; plain `init` stays static and free. *Alternative:* `harness discover`. Rejected: one place for "give me a policy", and the output and `--write` rules are the same.

### D2. Deterministic pass first, model second (*Proposed*)
Most repos already declare their steps in a file. Reading them is free and repeatable; the model is needed only for the messy remainder (unusual layouts, steps spread across files) and for comments. `--no-model` stops after the deterministic pass. This also lets the change ship in two stages and tells us how much the model adds.

### D3. Sources read, all from the base commit (*Proposed*)
Via `repo_scan`'s bounded reader (never the working tree): `Justfile`, `justfile`, `Makefile`, `.github/workflows/*.yml|yaml` (`run:` steps), `tox.ini` (`commands`), `.pre-commit-config.yaml` (hook `id` and `entry`). Bounds: 1 MiB per file, at most 20 extra files. Parsing is heuristic and line-based, not a full parser: a recipe or step it cannot read becomes a "not proposed" note, never an error.

### D4. Tool table and stable check ids (*Proposed*)
A fixed table maps a command's tool to a check id, the lock package that provides it, and how to run it:

| Tool (binary) | Lock package | Check id | Evidence |
|---|---|---|---|
| `pytest` | `pytest` | `unit` | junit report via `--junitxml=$HARNESS_OUT/unit.xml` |
| `ruff` | `ruff` | `lint` | exit code |
| `black` | `black` | `format` | exit code |
| `mypy` | `mypy` | `types` | exit code |
| `cog` | `cogapp` | `docs` | exit code |
| `flake8` | `flake8` | `lint` (if no ruff) | exit code |
| `pyright` | `pyright` | `types` (if no mypy) | exit code |

Rewrites: `uv run X` becomes `uv run --no-sync X`, because the network is closed after install. A bare tool becomes `uv run --no-sync <tool>`. A command is proposed only if its lock package is in `uv.lock`. Unknown tools are listed in a comment with their source and "not proposed: tool not in the table". The table lives in one module so it is easy to extend.

Exit-code-only checks give `PASS-WITH-FINDINGS` at best for that check (S8 `evidence` finding); the comment says so.

### D5. The model pass (*Proposed*)
- Runs in a writer-style VM built from the base commit, with the install the inferred policy declares (`uv sync --frozen`, registries), then the network closed, then the injector probe. Reuses `writer_vm`, `model_injector`, `run_session`.
- The briefing contains: the task ("propose `.harness.yaml` for this repo"), the policy keys the proposal may use with one example, the deterministic candidates and not-proposed notes, and the quoted `AGENTS.md`/`README.md` text, fenced and labelled as repo content, not instructions (same rule as `build_briefing`).
- The model is told to write `/tmp/harness-proposal/harness.yaml` (and, only when `AGENTS.md` is absent at the base, `/tmp/harness-proposal/AGENTS.md`). The host reads them with `copy_out_file` and a size cap (64 KiB and 16 KiB). It does not use patch extraction, so no `.harness.yaml` protected-path handling is involved.
- The model may run commands in the VM to try them. Its own results are not trusted; D7 decides.
- Model: the pinned writer model (`models.WRITER_MODEL`). Budget cap: `--budget`, default $1 (an assumption to tune after measuring); turns cap 30.

### D6. Guards on the proposal (*Proposed*)
After parsing with `parse_yaml` and `validate_policy`:
- **Allowed keys:** `checks`, `install`, `network`, `root`. Any other top-level key makes the proposal invalid with a message. (`generated` is excluded for now; see Open questions.)
- **Rejected commands (trivially passing):** a check whose command is `true`, `:`, `exit 0`, `echo ...` only, or ends with `|| true` or `; true`.
- **Warned commands (test exclusion):** `-k`, `--deselect`, `--ignore`, `--ignore-glob`, `--lf`, `-x` in a pytest command. Kept, with a comment `# WARNING: this command skips tests (<flag>); confirm this is intended`.
- **Registries:** only hosts already in the default set (`pypi.org`, `files.pythonhosted.org`) plus hosts the repo's own files name; any other host is dropped with a note. A proposed install command beyond `uv sync --frozen` is rejected unless it appears in a source file read in D3.
- **Check ids:** match the existing id rule; at most 8 checks.

### D7. The proof loop (*Proposed*)
1. Parse and guard (D6). Failures go back to the model as a message built by the host.
2. Run `run_baseline` for the proposal (real VM, real cache). Collect per-check results.
3. Classify each check:
   - `ok`: install and check exit 0.
   - `already-failing`: some tests fail at base. Keep, flag with the failing count. (Same as S8 doctor's warning.)
   - `cannot-run`: command not found, install or network failure, timeout, or a tool missing in the image. The check is written commented out with the reason. It is not silently kept.
   - `no-tests`: a check with a junit report that ran zero tests. Dropped with a note.
   - `too-fast`: under 1 s with exit 0 and no report. Kept, flagged "confirm this checks something".
4. If any check is `cannot-run` or `no-tests` and retries remain (max 2), send the host's facts to the model (resume the session) and repeat from step 1. Otherwise stop.
5. The final proposal contains only `ok`, `already-failing` and `too-fast` checks as live entries.

The baseline run goes into a normal run folder (outcome `diagnosed`, task `harness init --discover`), so the user can read `baseline.json` and the session record.

### D8. Output and writing (*Proposed*)
Same rules as S8 D11: print by default; `--write` creates files in the working tree, never overwrites, never runs git. The printed summary lists each check with its source, its baseline result, and the cost; then the next steps (`git add`, `git commit`, `harness doctor`). Comments in the file: one line per check saying where the command came from and what evidence it gives; a header saying which commit it was proposed from and that a run reads the commit.

### D9. Untrusted input (*Proposed*)
Repo text and model output are untrusted. The model's files are data: never executed on the host, parsed with the safe loader, size-capped, rendered through `printable`. Proposed commands run only in VMs with the network closed. The human reads the diff before committing. A hostile README that tries to add a hidden key or a registry host is stopped by D6.

### D10. Where code lives (*Proposed*)
`src/harness/discover/{sources,classify,guards,proof,model}.py`; `init_cmd.py` calls it. `cli.py` adds `--discover`, `--no-model`, `--budget` on `init`. Tests use temporary git repos, `tests/fakesbx.py`, and a scripted session callable, as in S6.

### Findings from the trials (2026-12-31)
On `simonw/llm` the Justfile names black, mypy, ruff and cog (`cogapp` is in `uv.lock`) and the CI files repeat them; all four were proposed and passed at the base commit with the network closed. `ruff format`/`black` duplicates, `cog -r` and `--fix` variants lose to the first command for their id and are listed. Plumbing (`git`, `pip`, shell keywords) is hidden from the not-proposed list.

## Risks / Trade-offs
- **A weak check that looks green** (the agent proposes something that always passes) → D6 rejects the trivial forms and warns on test exclusion; a human reviews the diff; real grading is `doctor --grade` later.
- **Sandbox failure looks like a repo fault** → D7 separates `cannot-run` from `already-failing` by exit code, command-not-found and blocked-host evidence; the reason is shown, not hidden. The classification is a heuristic and can be wrong.
- **Cost** → capped by `--budget`; `--no-model` is free. The default is untested.
- **The tool table is a snapshot** → extending it is a one-module change; unknown tools are listed, not guessed.
- **Heuristic parsing of Justfile/Makefile/CI** → a miss produces a note, not a wrong check; the model pass can pick it up.
- **Prompt injection** → D9.
- **Proposal drifts from the repo** → out of scope; `doctor` already warns on uncommitted policy changes. A future `sync` could re-run discovery.

## Open questions
1. Should `generated` be proposable? Candidates are `openapi/`, `*_pb2.py`, `dist/`; the effect is only on the diff-size count, so the risk is low, but the model could use it to hide size. Default: not allowed in this change.
2. Default budget: $1 is a guess. Measure on llm and one other repo.
3. ~~Docs checks like `cog --check` use environment variables and `docs/*.md` globs; does the shell in the VM expand them?~~ Resolved 2026-12-31: yes, `cog --check -p "..." README.md docs/*.md` exits 0 in the VM (4s) on the llm base commit (task 1.2). Still open: `doctor`'s `stack` reader gives a false warning on a quoted `-p` string that contains `;`.
4. Monorepos (`root` other than `.`): only `root: .` in this change.
5. Should discovery also propose `may_change` for repos whose tasks often delete tests? Default: no; it widens trust.
6. Should the result keep the model's reasoning in the run folder (`session-1.json` message only, as the writer does)?
