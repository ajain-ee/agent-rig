## Context

S2 (verdict engine) is built and defines `CheckSpec` (`id`, `junit`, `coverage`, `has_run_subset`, `may_change`, `tier`, `hidden`). Nothing yet produces one. PRD §7 steps 1 and 2 describe run start and policy loading; §8 gives the `.harness.yaml` shape; §9 defines INFERRED checks; §12 says host file operations refuse symlinks and run IDs are host-generated.

The policy file belongs to the repo owner but sits in a repo the agent can edit. Reading it from the base commit is what stops an agent rewriting its own exam. S1 is the first story that touches git and the filesystem.

## Goals / Non-Goals

**Goals:**
- A run always leaves a record: folder, `run.jsonl`, `report.md`, including every escalation.
- Policy is read only from the base commit and validated strictly.
- INFERRED checks are labelled and weak by definition, never silently stronger.
- One reusable host-file-safety primitive.
- Everything testable without a VM, network or model (temporary git repos in tests).

**Non-Goals:**
- Acting on `sandbox`, `network`, `protected`, `generated`, `paths`, `sensors` (S3 to S7). S1 validates and preserves them.
- Sandbox, baseline, gate, writer, budget and branch building.
- The final report layout (S7). S1 writes a stub.
- `harness init`, `doctor`, `setup`, `runs`, `report`, `gc` (other stories or deferred).
- Making INFERRED pytest checks write JUnit (see D5).

## Decisions

### D1. Policy is read from the base commit, never the working tree
`git show <base>:.harness.yaml` with the base SHA from `git rev-parse HEAD`. The bytes returned are the policy; no working-tree file is opened. If the working-tree file exists and differs from the base bytes, print one notice line ("working-tree .harness.yaml differs from base; using base") and log it in `run.jsonl`. A missing file at base means "no policy" (inference). Any other git failure is an error that ends the run (D7).

*Alternative:* read the working tree. Rejected: lets the agent or a hurried user change the gate.

### D2. Strict schema, unknown keys rejected
The whole PRD §8 schema is validated at every level (top-level keys, each check's keys, `reports`, `network`, `paths.*`, `sensors`). An unknown key at any level is a validation error naming the key and its path. Types are checked (strings, lists, ints, numbers). Duplicate YAML keys are an error (PyYAML silently keeps the last one, so a custom loader that detects duplicates is needed). YAML anchors and aliases are rejected, and non-plain tags are rejected (`safe_load` semantics).

*Alternative:* ignore unknown keys. Rejected: `protectd:` would silently disable a protection.

### D3. Validate everything, act on `checks` and `may_change`
Later stories read the other keys. Validating them now means a bad file fails at the start of the run, not three stories later. The parsed policy object keeps them as typed, immutable data. S1 itself uses only `checks` and `may_change`.

### D4. Policy object wraps `CheckSpec`
`CheckSpec` has no command, but the gate must know what to run. The loader returns a `Policy` holding, per check, a `PolicyCheck(spec: CheckSpec, run: str, run_subset: str | None, source: DECLARED | INFERRED)`. `CheckSpec` stays unchanged so the S2 contract is not disturbed. `may_change` on each `CheckSpec` is the repo-wide list merged with the per-task `--may-change` globs and any per-check list (as the S2 contract says).

### D5. INFERRED checks are exit-code only (keep PRD §9 as written)
The fixed table (data, not logic):

| Manifest | Candidate command |
|---|---|
| `pyproject.toml` | `uv run pytest -q` |
| `package.json` with a `test` script | `npm test` |
| `go.mod` | `go test ./...` |
| `Makefile` with a `test` target | `make test` |
| `pom.xml` | `mvn -q test` |

Each inferred check has no `junit` or `coverage`, `has_run_subset` false, source INFERRED. The baseline (S5) proves them. Several manifests can match, giving several checks. Inferring a JUnit-producing pytest command is deliberately left out: it would blur "INFERRED means weak evidence". It can be a later change.

*Alternative:* have the pytest entry add `--junitxml`. Rejected for S1: contradicts §9 and enlarges the story.

### D6. Manifests are read from the base commit too
Inference lists and reads manifest files with `git ls-tree` and `git show` on the base SHA, for the same reason as D1. For `package.json` and `Makefile` the check looks for a `test` script or target. A manifest that fails to parse is ignored for inference (not an error).

### D7. Failure modes map to outcomes
- No policy file and nothing inferable: `ESCALATE(no-checks)` with a readiness note saying what to declare.
- Policy file exists but is invalid (YAML error, duplicate key, unknown key, wrong type, unreadable bytes): `ESCALATE(bad-policy)`, with the first few errors in the report.
- Not a git repository, or `HEAD` has no commit: usage error before a run exists (exit non-zero, no run folder). There is no base to record, so no run starts.
- Policy valid but the checks list is empty (`checks: []`): treated as no policy checks, so inference does not apply (the owner declared a policy) and the run ends `ESCALATE(no-checks)`.

`ESCALATE(bad-policy)` is a **new reason**, an amendment to PRD §7. Reusing `no-checks` or `infra` would give a misleading message.

### D8. Policy hash covers raw base bytes
`sha256` of the exact bytes from `git show` (hex). A reformat changes the hash and invalidates the baseline cache; that is safer than a normalised hash that could hide a semantic change. With no policy file, the hash is of the empty string plus the inferred command list, so inferred baselines are still cacheable.

### D9. Run ID: sortable and unguessable enough
`<UTC timestamp to seconds>-<8 hex random chars>`, for example `20261225T125836Z-8f3a2c1d`. Sortable so `harness runs` (later) lists in order for free. Generated on the host with `secrets`; never accepted from input. The run folder is created with `mkdir` that fails if it exists.

### D10. Run store layout and `run.jsonl`
`~/.harness/runs/<id>/` (root overridable with `HARNESS_HOME` so tests never touch the real home). Files in S1: `run.jsonl`, `report.md`. Later stories add `patch.diff` and `baseline.json`. `run.jsonl` is append-only, one JSON object per line, each with a UTC `ts` and an `event` name. Each line is flushed on write (no `fsync`; a local developer tool does not need it). Events in S1: `run.started` (id, base SHA, task, cwd), `policy.notice`, `policy.loaded` (source, hash, check ids and sources), `policy.invalid` (errors), `run.ended` (outcome, reason).

*Alternative:* `fsync` each line. Rejected: cost for no benefit at this scale.

### D11. One host-file-safety module
All run-store writes go through it. It refuses: a symlink as the target, a symlink anywhere in the path below the store root, and any path that resolves outside the root. It uses `os.open` with `O_NOFOLLOW` and `O_EXCL` where creation is expected. It is small and has its own tests (a symlinked run folder, a symlinked `report.md`, a `..` path). S5 (patch handling) and S7 (branch builder) reuse it.

### D12. `report.md` stub
Written for every outcome in S1 (all S1 outcomes are escalations or "policy loaded, nothing further implemented"). Content: run ID, task, base SHA, outcome and reason, policy source (declared or inferred, hash), check list, and any validation errors. Explicitly a stub; S7 owns the final layout and must keep this information. Written last, after `run.ended`.

When policy loads and checks exist, the S1-only command has nothing more to do. It records `run.ended` with outcome `started` (no verdict). S3 to S7 replace that ending with the real flow.

### D13. CLI is `argparse`, YAML is `pyyaml`
`argparse` adds no dependency and fits seven small commands. `pyyaml` is the one new dependency, used through a `SafeLoader` subclass that rejects duplicate keys and aliases. Only `run` exists in S1.

*Alternative:* `click` or `typer`. Rejected: not needed yet; can be swapped later because commands stay thin wrappers over library functions.

### D14. Library functions, thin CLI
`start_run(...)`, `load_policy(repo, base_sha)` and `infer_checks(repo, base_sha)` are plain functions taking explicit arguments, so tests call them directly on temporary git repos. The CLI only parses arguments and calls them.

## Risks / Trade-offs

- **Strict schema may reject a field a user legitimately needs** → The error names the key and its path; adding a key is a one-line schema change. Chosen on purpose over silent loss.
- **Hand-written YAML duplicate-key detection** can have gaps → Covered by tests for duplicates at top level and inside a check.
- **Inference table goes stale or guesses wrong** → Labelled INFERRED and proved by the baseline (S5); a wrong guess fails the baseline, not the user's code.
- **`ESCALATE(bad-policy)` is not in the PRD** → Recorded as an amendment; `docs/prd.md` is updated when this change is applied.
- **The report stub could harden into the real format** → Documented as a stub; S7 owns the layout.
- **`HARNESS_HOME` override** could be used to point the store somewhere unsafe → Same symlink and path checks apply; it is a user-controlled setting on the user's own machine.

## Open Questions

- Should `harness run` refuse to start when the working tree is dirty, or just warn? S1 only warns about policy drift. A general dirty-tree rule may belong with the branch builder (S7).
- Retention and `harness gc` (30-day default in the PRD) are not part of S1. Should the run folder record its creation time for that, or is the ID timestamp enough? The ID is enough for now.
