## 1. Pre-checks (short, before code)

- [x] 1.1 In a throwaway `claude` VM measure which tools the sandbox image has (`python3`, `uv`, `git`, `make`, `go`, `java`, `mvn`, `node`, `npm`, `curl`, `gitleaks`); write the result in `design.md` D6 and open question 1
- [x] 1.2 Reproduce the probe on a tiny uv project (committed `uv.lock`, one dependency, pytest in the `dev` group) with `harness run`, confirm the baseline install fails with the blocked host, and keep the project as a fixture under `tests/fixtures/` for the opt-in test
- [x] 1.3 Confirm `$HARNESS_OUT` is outside the tree and that a declared check writing `--junitxml=$HARNESS_OUT/unit.xml` is read by the baseline (a declared-policy run with a fake or the real adapter); record it in `design.md` D9

## 2. Inference fix (root cause of the probe)

- [x] 2.1 `inference.py`: add `registries` to `InferenceRule`; the pyproject rule sets `pypi.org` and `files.pythonhosted.org`; `infer_checks` puts them on `Policy.network_registries` only when the install is inferred
- [x] 2.2 Tests: lockfile gives install and registries, no lockfile gives neither, a declared policy is untouched, the inferred policy hash and the baseline cache key are unchanged by the registries
- [x] 2.3 Update `docs/policy-and-run-store-contract.md` and `docs/gate-contract.md` (inferred installs declare registries)

## 3. Repo scan

- [x] 3.1 `gitutil.py`: `list_tree(repo, sha, limit)` (one `ls-tree -r -z --full-tree`, truncation flag) and `status_paths(repo, paths)` (`status --porcelain -z -- <paths>`); tests on temporary repos including a path with odd characters
- [x] 3.2 Create `src/harness/repo_scan.py`: the facts dataclass and `scan(repo)`; bounds (200,000 entries, 1 MiB per file, 50 files); every skip recorded
- [x] 3.3 Detection: manifests, regular-file `uv.lock`, pytest evidence (`[tool.pytest`, `pytest.ini`, `conftest.py`, test files, dependency name), git and path sources in `pyproject.toml` and `uv.lock`, submodules, symlinks, `AGENTS.md`, Docker files and `testcontainers`, top-level directories with file counts
- [x] 3.4 Tests for each scenario of `repo-scan`: working-tree file ignored, uncommitted edit noticed, each detection (positive and negative), huge lockfile, huge tree, hostile path names shown quoted

## 4. Doctor: machine and repo layers

- [x] 4.1 `sandbox/setup.py`: `register(..., cheap=True)`; mark `smoke` and `model-canary` as not cheap; test that `setup` still runs all of them in the same order
- [x] 4.2 Create `src/harness/doctor.py`: `SANDBOX_TOOLS` table (D6), the findings of D5 as small functions over the facts, rendering in sections with fix hints and the one-line next step, exit codes
- [x] 4.3 Tests for each repo finding and each scenario of `harness-doctor` (machine layer with a fake `SetupContext`, repo layer with temporary repos): all clear, failure and exit codes, outside a repo, cheap vs `--full`, uncommitted, invalid policy, no checks, inferred, evidence, node, unverified tool, install without registries, no lockfile, git source, no `AGENTS.md`, Docker
- [x] 4.4 CLI: `harness doctor [--full] [--baseline]`; test that doctor writes nothing to the repo (`git status` unchanged)

## 5. Doctor: baseline layer

- [x] 5.1 `runstore.py`: outcome `diagnosed` and its label; the report for a doctor run lists the findings
- [x] 5.2 In `doctor.py`: gate the baseline on the earlier layers, create the run folder (task `harness doctor`), call `run_baseline` with the real cache and the adapter, map results to lines (install, per check, already failing, cache)
- [x] 5.3 Tests with `tests/fakesbx.py` and a stubbed baseline: pass, install failure with blocked hosts, tests already failing, `BaselineInfra`, skipped on a machine failure, cache hit creates no VM, no injector and no writer are started
- [x] 5.4 Opt-in test (`HARNESS_SBX_TESTS=1`): `doctor --baseline` on the probe fixture passes after task 2 (and would have failed before)

## 6. Init

- [x] 6.1 Create `src/harness/init_cmd.py`: the supported-repo rule (D9) with a reason for each refusal; the `.harness.yaml` proposal text; validate it with `parse_yaml` and `validate_policy` before use
- [x] 6.2 `AGENTS.md` skeleton (D10) from the facts; hostile directory names quoted
- [x] 6.3 Printing and writing (D11): readiness summary, proposed files, next steps with the exact git commands; `--write` through `safefs`, exclusive create, never overwrite, symlink in the way, existing `AGENTS.md` skipped, existing policy refused
- [x] 6.4 CLI: `harness init [--write]`; exit codes (0 proposed or written, 1 cannot propose, 2 usage)
- [x] 6.5 Tests: golden proposal for a supported repo, parsed back through the real policy parser; each refusal; git source comment; `AGENTS.md` layout; write and no-overwrite; the round trip (scan, propose, commit into the temp repo, `doctor` shows declared policy and clean evidence); no `git` command that changes the repo is run

## 7. Docs

- [x] 7.1 `docs/doctor-and-init-contract.md`: the commands, the findings table, what is detected and how, what is not, exit codes, the inference fix
- [x] 7.2 Update `docs/stories.md` (S8, S9), PRD §8 (`doctor` splits into readiness and grading; grading stays later) and the "simplest start" wording in the earlier contracts

## 8. Real use

- [x] 8.1 Run `harness doctor` on this repository and on the probe fixture; record what it says and fix anything misleading
- [x] 8.2 On the probe fixture: `harness init --write`, commit, `harness doctor --baseline`, then a `harness run` that reuses the cached baseline; record time and result
- [x] 8.3 Run `harness doctor` and `harness init` on one real repository of yours; record false positives and gaps in `design.md` risks
