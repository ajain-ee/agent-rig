## 1. Project setup

- [x] 1.1 Add `pyyaml` to `pyproject.toml` and a `[project.scripts]` entry `harness = harness.cli:main`
- [x] 1.2 Create module layout under `src/harness/` (`cli`, `policy`, `inference`, `runstore`, `safefs`) and a `tests/` layout using temporary git repos
- [x] 1.3 Add a test helper that builds a throwaway git repo with chosen files at a commit

## 2. Host file safety (D11)

- [x] 2.1 Implement the symlink-refusing, root-confined file operations (`O_NOFOLLOW`, `O_EXCL`, resolved-path check)
- [x] 2.2 Tests: symlinked target, symlinked parent folder, `..` escape, normal write

## 3. Run store (run-store spec)

- [x] 3.1 Implement run ID generation (timestamp plus random hex) and exclusive run-folder creation, with `HARNESS_HOME` override (D9, D10)
- [x] 3.2 Implement the append-only `run.jsonl` writer with flush per line and the S1 event set
- [x] 3.3 Implement the `report.md` stub writer (D12) covering every outcome
- [x] 3.4 Tests: sortable IDs, no reuse, append-only behaviour, stub contents per outcome

## 4. Policy loading (policy-loading spec)

- [x] 4.1 Implement base-commit reading with `git rev-parse` and `git show`, and the missing-file versus git-error distinction (D1, D7)
- [x] 4.2 Implement the safe YAML loader rejecting duplicate keys, anchors, aliases and non-plain tags (D2)
- [x] 4.3 Implement the strict schema validator for the whole PRD §8 shape with path-named errors (D2, D3)
- [x] 4.4 Build `Policy` and `PolicyCheck`, producing `CheckSpec` and merging `may_change` from repo, task and check (D4)
- [x] 4.5 Implement the policy hash over raw base bytes (D8)
- [x] 4.6 Implement working-tree drift notice (D1)
- [x] 4.7 Tests: every scenario in the spec, including typo key, nested unknown key, wrong type, duplicate key, alias, duplicate check id and empty mapping

## 5. Check inference (check-inference spec)

- [x] 5.1 Implement the manifest table and base-commit manifest reading (D5, D6)
- [x] 5.2 Implement `package.json` test-script and `Makefile` test-target detection, ignoring unreadable manifests
- [x] 5.3 Label inferred checks and give them no reports and no `run_subset`
- [x] 5.4 Tests: each manifest, multiple manifests, declared policy wins, working-tree-only manifest ignored, empty repo

## 6. CLI and outcomes

- [x] 6.1 Implement `harness run "<task>"` with `--may-change` (argparse), calling `start_run`, `load_policy` and `infer_checks` (D13, D14)
- [x] 6.2 Map outcomes: `ESCALATE(no-checks)`, `ESCALATE(bad-policy)`, policy loaded with `run.ended` outcome `started`, and the no-run-folder usage errors (D7)
- [x] 6.3 End-to-end tests on temporary repos for declared policy, inferred pytest, empty repo, broken policy and empty `checks: []`

## 7. Docs

- [x] 7.1 Add `ESCALATE(bad-policy)` to the escalation reasons in `docs/prd.md` §7
- [x] 7.2 Write `docs/policy-and-run-store-contract.md` (what S3 to S7 can rely on: `Policy`, `PolicyCheck`, policy hash, run folder layout, safe-file module)
- [x] 7.3 Run the full test suite (S2 tests included) and confirm it passes
