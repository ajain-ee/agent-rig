## Why
`harness init` (S8) proposes one check, `unit`, from `pyproject.toml` and `uv.lock`. It runs nothing and knows nothing about the lint, type and docs steps a repo already defines. A real trial on `simonw/llm` (2026-12-31) showed the cost: the agent's patch passed the gate (`PASS`), but the repo's own `cog --check` failed on it, because the gate only ran pytest. The repo declares those steps in its `Justfile` (black, cog, mypy, ruff), yet a developer has to know the harness well enough to copy them into `.harness.yaml` by hand. That can take months to learn, and until then runs prove less than the repo's own CI does.

The harness already has the pieces to do this discovery: Claude access, a sandbox VM, a model injector, a policy parser and a real baseline. This change uses them so the developer reviews a proposal instead of writing one.

## What Changes
- **`harness init --discover`** (new flag on S8's `init`): proposes a fuller `.harness.yaml`, with one comment per check saying where the command came from.
  1. **Deterministic pass (no model, free).** Reads the commands the repo already declares at the base commit: `Justfile`, `Makefile`, `.github/workflows/*.yml` `run:` steps, `tox.ini` `commands`, `.pre-commit-config.yaml`. Maps known tools (pytest, ruff, black, mypy, cog, flake8, pyright) to stable check ids and rewrites `uv run X` to `uv run --no-sync X`. A tool is proposed only if its package is in `uv.lock`, because the VM installs only what the lock names. Anything else is listed in a comment as "not proposed", with the reason.
  2. **Model pass (opt out with `--no-model`).** A Claude session in a sandbox VM reads the repo and the deterministic candidates and writes the proposal, with a comment on every check. It can try a command inside the VM.
  3. **Proof loop.** The harness, not the model, decides. It parses the proposal with the real policy parser, runs the real baseline in a VM, and sends host-computed failures back to the model for at most two retries within a small budget.
- **Guards on what the proposal may contain.** Only `checks`, `install`, `network.registries` and `root`. Never `protected`, `may_change`, `paths`, `sensors` or `sandbox`. Checks that cannot pass (`true`, `|| true`) are rejected. Checks that exclude tests (`-k`, `--deselect`, `--ignore`) are kept but marked with a warning comment.
- **Failure classes at baseline** are reported separately: passes; already-failing tests (kept, flagged); cannot run in the sandbox (missing tool, closed network), proposed commented out with the reason; zero tests; suspiciously fast.
- **Output is a proposal a human commits.** Printed by default; `--write` creates files in the working tree; nothing is staged or committed. A summary shows the run folder, the cost and each check's baseline result.
- Not in this change: `sensors`, model or budget selection, grading checks (`doctor --grade`), languages other than Python/uv, regenerating the file on repo change, editing an existing `.harness.yaml`.

## Capabilities
### New Capabilities
- `check-discovery`: what discovery reads, how candidates are classified and guarded, how the model pass and the proof loop work, and how baseline results are reported.
- `init-discover`: the `--discover` and `--no-model` flags, budget, output, exit codes and what is written.

### Modified Capabilities
None. This change depends on S8 (`harness-init`, `repo-scan`, `harness-doctor`), which is not archived yet, so it adds capabilities instead of modifying them.

## Impact
- New code (names settled in design): `src/harness/discover/` (`sources.py` readers, `classify.py` tool table and rewrites, `guards.py`, `proof.py` loop, `model.py` session and prompt), and `init_cmd.py` gains the flags. `cli.py` gets `--discover`, `--no-model` and `--budget` on `init`.
- Reuses: S8 `repo_scan`, `init_cmd.validate`, `policy.parse_yaml` and `validate_policy`; S5 `run_baseline` and `BaselineCache`; S4 `model_injector`; S6 `writer_vm`, `run_session` and `build_briefing`'s fencing idea; S3 `copy_out_file`; run folder from S1.
- Docs: `docs/doctor-and-init-contract.md` gets a `--discover` section; `docs/improvements.md` B, F1 and F2 link here.
- Cost: the model pass is one session plus up to two retries; target under $1 on a repo like llm. This target is an assumption, not measured.
- Open risks: weak or excluded checks that look green; a check that fails for sandbox reasons looks like a repo fault; repo text is untrusted input to the model. See `design.md`.
