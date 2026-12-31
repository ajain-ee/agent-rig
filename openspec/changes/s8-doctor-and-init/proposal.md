## Why

`harness run` finds out whether a repo is usable only by trying: it loads the policy, infers checks, installs dependencies in a VM, and runs the baseline. A wrong setup costs a VM and minutes before it shows. A probe on 2026-12-30 showed how easily that goes wrong: a plain `pyproject.toml` + `uv.lock` project (the case the docs call the simplest start) ends `ESCALATE(infra)` at the baseline, because the inferred policy declares an install command but no `network.registries`, so the install window never opens and `uv sync --frozen` gets `403` from `files.pythonhosted.org` under `deny-all`. Nothing tells the user that before the run, and nothing helps them write the `.harness.yaml` that would fix it.

Two commands close that loop: `harness doctor` says what is missing (machine and repo) and why, and `harness init` proposes the files that fix it. They share one reader of the repo.

## What Changes

- **`harness doctor`**: a readiness report in layers, cheapest first, ending with the next step. Machine layer reuses `setup`'s checks (without the VM smoke test and the model call unless `--full`). Repo layer is static and free: base commit, uncommitted edits to files that matter, policy validity, whether checks exist and are declared or inferred, per-test report evidence, whether the sandbox image can run the check commands, install and registries, lockfile and git sources, submodules and symlinks, `AGENTS.md`, Docker use. `--baseline` runs the real baseline in a VM (no model tokens), reports install and per-check results, and warms the baseline cache. Exit 1 when any check fails, 0 otherwise.
- **`harness init`**: reads the base commit and proposes `.harness.yaml` and an `AGENTS.md` skeleton. It proposes only what it can prove from the repo (Python with `uv.lock` and pytest evidence; anything else gets an explanation and no file). The proposal is validated by the real policy parser before it is shown. It prints by default; `--write` creates the files in the working tree and never overwrites an existing one. It never runs git: it says what to commit, because policy is read from the commit.
- **Repo scan** (new shared module): one bounded read of the base commit's tree and manifests into a facts object that both commands use.
- **Inference fix** (modified capability): an inferred `uv sync --frozen` install now carries the default registries (`pypi.org`, `files.pythonhosted.org`), so the install window opens. This is the root-cause fix for the probe above, independent of the new commands.
- `harness setup`'s check registry gains a `cheap` flag so `doctor` can reuse it. No change to what `setup` does.
- Not in this change: mutation or spot-check grading of the checks (`doctor --grade`), `--json` output, languages other than Python/uv (the sandbox image has no node), `harness report|runs|gc`, `sync`, `--pr`, running git for the user.

## Capabilities

### New Capabilities
- `repo-scan`: reading facts from the base commit (tree, manifests, lockfile sources, structure, docs) once, bounded and never from the working tree except for the uncommitted-edits check.
- `harness-doctor`: the command, its layers and findings, the fix hints, `--full`, `--baseline` and exit codes.
- `harness-init`: the proposal rules, validation, writing, the `.harness.yaml` and `AGENTS.md` contents and refusals.

### Modified Capabilities
- `check-inference`: the inferred install step also carries the default registries so the network window opens.

## Impact

- New code: `src/harness/repo_scan.py`, `src/harness/doctor.py`, `src/harness/init_cmd.py` (names settled in design); `gitutil.py` gains a bounded recursive tree listing and a status check; `inference.py` adds registries to the inferred policy; `sandbox/setup.py` adds the `cheap` flag; `cli.py` adds `doctor` and `init`; `runstore.py` gets the outcome `diagnosed` for a doctor baseline run.
- Reuses S1 (`load_policy`, `infer_checks`, `validate_policy`), S3 (`SetupContext`, `run_checks`, `SbxAdapter`), S5 (`run_baseline`, `BaselineCache`) and S7 (run folder, report). `doctor --baseline` creates a normal run folder.
- Docs to update: `docs/stories.md`, PRD §8 (`doctor` splits into readiness and grading), `docs/policy-and-run-store-contract.md` and `docs/gate-contract.md` (inferred installs now declare registries), and a new `docs/doctor-and-init-contract.md`.
- Tests are host-only with temporary git repos and `tests/fakesbx.py`; one opt-in test (`HARNESS_SBX_TESTS=1`) runs `doctor --baseline` on a tiny uv project, which also checks the inference fix on a real VM. No model tokens.
- Open risks: which tools the sandbox image really has (only "Python 3.14 and uv, no node" is documented; task 1.1 measures it), how well text detection finds pytest and private git sources, and that `init` output for a repo it has not seen may need hand edits. See `design.md`.
