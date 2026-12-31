## Why

Every later story (sandbox, gate, loop, report) assumes a run already exists: an ID, a base commit, a run folder, a policy saying which checks judge the work, and a log. Nothing creates these yet. S2 defined `CheckSpec` but nothing produces it. S1 is also the first code that touches git and the filesystem, so the trust rules (policy from the base commit, host-made IDs, no symlinks) must be set here and reused by every later story.

## What Changes

- Add a `harness run "<task>"` entry point (argparse, no new CLI dependency) that starts a run: host-generated run ID, base SHA from `git rev-parse HEAD`, run folder `~/.harness/runs/<id>/`.
- Load policy from the base commit with `git show <base>:.harness.yaml`. Working-tree edits are ignored; if the working-tree file differs from base, print a one-line notice.
- Validate the whole `.harness.yaml` schema, and **reject unknown keys** (a typo such as `protectd:` must never silently drop a protection). Only `checks` and `may_change` are acted on in S1; the other keys are validated and kept for later stories.
- Produce a `CheckSpec` per declared check (the S2 type), plus the command to run, and a policy hash computed over the raw bytes from `git show`.
- With no policy file, infer checks from manifests using a fixed table, label them INFERRED, and give them exit-code-only evidence (PRD §9). With nothing inferable, end `ESCALATE(no-checks)`.
- A policy file that exists but is unreadable or invalid ends the run as `ESCALATE(bad-policy)`, a **new escalation reason** added to the PRD §7 list. The run folder, `run.jsonl` and `report.md` are still written.
- Every run, including every escalation, writes an append-only `run.jsonl` and a minimal `report.md` stub (verdict, reason, run ID). S7 later grows the report.
- Add one small host-file-safety module that refuses symlinks and agent-chosen paths, used for all run-store writes and reusable by S5 and S7.

## Capabilities

### New Capabilities
- `policy-loading`: Reading `.harness.yaml` from the base commit, strict schema validation, `CheckSpec` production, policy hash, and the `bad-policy` escalation.
- `check-inference`: The fixed manifest-to-command table, INFERRED labelling, exit-code-only degradation, and the `no-checks` escalation.
- `run-store`: Run start (host-made ID, base SHA, run folder), `run.jsonl`, the `report.md` stub for every outcome, and symlink-refusing host file operations.

### Modified Capabilities
<!-- None. No existing specs under openspec/specs/. -->

## Impact

- New modules under `src/harness/` (CLI, policy, inference, run store, host-file safety) and a `[project.scripts]` entry in `pyproject.toml`.
- One new runtime dependency: `pyyaml` (`safe_load` only).
- **PRD amendment:** `ESCALATE(bad-policy)` is added to the escalation reasons in §7. `docs/prd.md` should be updated when this change is applied.
- S3, S4, S5 and S6 will read policy keys that S1 validates but does not yet use (`sandbox`, `network`, `protected`, `generated`, `paths`, `sensors`).
- S5 will use the policy hash as part of the baseline cache key.
- S7 grows the `report.md` stub and maps outcomes to final verdicts.
- No VM, network or model is used.
