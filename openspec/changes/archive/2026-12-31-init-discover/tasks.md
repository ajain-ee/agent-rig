## 1. Pre-checks (short, before code)
- [x] 1.1 Read the `Justfile`, `.github/workflows/` and `pyproject.toml` of `simonw/llm` and one other Python repo; list the commands and tools they declare, and check each tool's package is in `uv.lock`; write the findings in `design.md` D4
- [x] 1.2 In a real VM, run the `llm` lint commands (`ruff check .`, `black . --check`, `mypy llm`, `cog --check ... README.md docs/*.md`) with the closed network after `uv sync --frozen`; record which work and how the shell expands `docs/*.md` and the `-p` argument (open question 3)
  - Done by hand on 2026-12-31 (`doctor --baseline`, run `20261231T083647Z-b0fb1e2f`): `format` 2s, `types` 6s, `lint` 1s, `docs` 4s, all exit 0 at the base commit with the network closed. The `docs` command with the `-p "import sys, os; ..."` argument and `docs/*.md` works as written. Side finding: `doctor`'s `stack` check warns on `sys._called_from_test=True` and `os.environ[...]` because its command reader splits on `;` inside a quoted `-p` string. It is a false positive of the heuristic.
- [x] 1.3 Check that a Claude session in the writer VM can write to `/tmp/harness-proposal/` and that `copy_out_file` reads it; record the size and time

## 2. Sources and classification (deterministic, no model)
- [x] 2.1 `discover/sources.py`: bounded readers for `Justfile`, `Makefile`, workflow `run:` steps, `tox.ini`, `.pre-commit-config.yaml`; unreadable items become notes
- [x] 2.2 `discover/classify.py`: the tool table (D4), `uv run` rewrite, lock-package check, "not proposed" reasons, precedence (`ruff` over `flake8`, `mypy` over `pyright`)
- [x] 2.3 Tests on temporary git repos: Justfile, Makefile, workflow, tox, pre-commit; tool missing from the lock; unknown tool; working-tree edit ignored; oversized file; hostile names shown through `printable`

## 3. Guards and proposal text
- [x] 3.1 `discover/guards.py`: allowed keys, trivial-command rejection, test-exclusion warning, registry filter, check count limit
- [x] 3.2 Proposal text writer: header comment, one comment per check (source, evidence, baseline result), commented-out checks, not-proposed list; validate through `parse_yaml` and `validate_policy` before use
- [x] 3.3 Tests: each guard, each scenario in `check-discovery`; round trip: proposal parsed back by the real policy parser
- [x] 3.4 CLI: `harness init --discover --no-model [--write]`; tests that no VM or session starts and the working tree is unchanged without `--write`

## 4. Proof loop
- [x] 4.1 `discover/proof.py`: run `run_baseline` for a proposed policy and classify each check (`ok`, `already-failing`, `cannot-run`, `no-tests`, `too-fast`); run folder outcome `diagnosed`
- [x] 4.2 Use the proof loop on the deterministic proposal when `--no-model` is combined with `--discover` (`--baseline` behaviour decided in design open question; default: run it when the machine layer passes)
- [x] 4.3 Tests with `tests/fakesbx.py`: all pass, already-failing kept, cannot-run commented out, zero tests dropped, too-fast flagged, no VM when the machine layer fails

## 5. Model pass
- [x] 5.1 `discover/model.py`: the briefing (task, allowed keys with one example, candidates, fenced repo text); host-built retry message from the classification
- [x] 5.2 Session wiring: `writer_vm` with the inferred install, `model_injector`, `run_session` with the budget and turn caps, `copy_out_file` of `/tmp/harness-proposal/`, size caps, safe parse
- [x] 5.3 Retry loop (at most two) and budget and retry-limit stops
- [x] 5.4 Tests with scripted sessions: oversized output, forbidden key, hostile README, retry then success, retry limit, budget reached
- [x] 5.5 Opt-in test (`HARNESS_SBX_TESTS=1`): `init --discover` on a small fixture with a real VM
  - `tests/test_discover_sbx_integration.py` passed on a real VM (191 s, 2026-12-31). It also covers 1.3: the model wrote `/tmp/harness-proposal/harness.yaml` in the writer VM and `copy_out_file` read it.

## 6. Output, docs and trial
- [x] 6.1 Summary table, cost, run folder and next steps; `--write` rules; `AGENTS.md` only when absent; exit codes
- [x] 6.2 Update `docs/doctor-and-init-contract.md`; link `docs/improvements.md` sections B, F1 and F2 to this change
- [x] 6.3 Trial: run `init --discover` on `simonw/llm` at the base commit and compare the result with the hand-written checks (`lint`, `types`, `format`, `docs`); record the cost, time and any wrong check
- [x] 6.4 Trial on one repo that has no Justfile or CI file, to see what the model pass adds
  - Results 2026-12-31 (`simonw/llm`, base `89ade36` with the hand-written policy removed): 3 m 48 s, $0.094. Found all four hand-written checks (`lint`, `types`, `format`, `docs`) plus `unit`, each with the Justfile recipe as source and an `ok` baseline (`format` 2 s, `docs` 4 s, `types` 6 s); `unit` showed 3 of 1617 tests already failing. No wrong check. `lint` was flagged "too fast" (about 1 s). `docs` was attributed to "the model pass" because the model changed the command slightly. First run listed 66 "not proposed" items (shell keywords, `git`, `pip`); `classify.QUIET` now hides those, leaving 18.
  - Results 2026-12-31 (this repo, no Justfile or CI): 1 m 43 s, $0.054. The model added nothing the deterministic pass could not (one `unit` check, 988 tests pass), plus an `AGENTS.md` that correctly says no lint, type or docs tooling is declared. Its value here is the proof and the `AGENTS.md`, not discovery.
