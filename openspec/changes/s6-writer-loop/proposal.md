## Why

S2 to S5 built everything except the agent: a verdict engine, a sandbox adapter, a model injector and a gate that checks a patch in a fresh VM. `harness run` still ends at `started`. S6 adds the writer and the host-driven loop that turns the pieces into a run: the agent works in an untrusted VM until the gate is green, or the run escalates with a reason.

Spikes on 2026-12-30 (`sbx` v0.57.0, `claude` 2.1.358, Haiku) showed the design works without a host mount and gave the facts the loop needs. They are recorded in `design.md`.

## What Changes

- **Writer VM, no host mount.** The host materialises the base commit's tree, adds a one-commit local `.git` (fixed identity, no history, no remotes), and copies it into a `claude` VM with `prepare` (S5). Dependencies come from the same install window as the gate (registries open, then revoked, VM restarted, injector re-probed). The only network rule that remains is the injector's.
- **Briefing**: task, plus `AGENTS.md` and `CLAUDE.md` read from the **base commit** and quoted as data (the writer runs with `--setting-sources ""`, so it never reads them itself). Sent on stdin, never on a command line.
- **Writer session**: `claude -p --setting-sources "" --model <WRITER_MODEL> --output-format json --permission-mode bypassPermissions --max-turns <n>`, environment from the injector, `--resume <session_id>` between gates. The JSON result is parsed even on a non-zero exit and classified: success goes to the gate, turn exhaustion and timeouts are limits, everything else is a hard stop and never "gate red".
- **Patch extraction** against the host-recorded baseline commit (not `HEAD`, so the agent cannot move it). The patch is byte-identical to one made against the base SHA (measured), so S5's intake applies it unchanged. It comes out through `copy_out_file`.
- **The loop**: session, extract, pre-check (no change, diff size), gate, then decide. Green ends the run `gated`. Red resumes the writer with a bounded teaching message built from the gate's feedback plus the protected paths the gate restored. The same failing set as the previous gate ends `ESCALATE(loop)`. Retry, turn, wall-clock and diff-size limits end `ESCALATE(limit)`. A timeout with no model traffic in that session ends `ESCALATE(infra)`.
- **Two seams S5 left open are closed here**: an empty effective patch (nothing changed, or only protected paths) must not pass, and `PatchRejected` is split by kind, because a symlink or an executable bit is the agent's behaviour and is retryable, while a patch that does not apply is an infrastructure fault.
- `harness run` is wired end to end: policy, baseline, injector, writer VM, loop, destroy VM, stop injector. It records the last verified patch and a terminal outcome. **S7 builds the branch, the budget meter and the final PASS verdict**, so S6 ends a green run with outcome `gated`.
- Not in this change: branch builder, budget meter and cost caps (S7), triage, validator, harness plugin and `--plugin-dir`, OpenSpec scenarios in the briefing, hidden checks, the large path, streaming output and a live meter (`exec` is batch), a registry proxy, running the baseline in parallel with the writer.

## Capabilities

### New Capabilities
- `writer-session`: building the writer VM, the briefing, running and resuming `claude`, classifying a session result, and extracting the patch.
- `writer-loop`: the host-driven loop, its decisions and escalation reasons, limits, the teaching message, and the end-to-end wiring of `harness run`.

### Modified Capabilities
- `patch-intake`: a rejected patch carries a kind (`agent`, `size`, `apply`) so the loop can tell the agent's behaviour from an infrastructure fault; the rejection no longer implies `ESCALATE(infra)` by itself.
- `run-store`: new writer and loop events, new escalation reason `no-change`, new outcome `gated`, and a run no longer ends `started` once the loop exists.

## Impact

- New code: `src/harness/writer/` (tree and local repo builder, briefing, session runner and classifier, extraction, teaching message) and `src/harness/loop.py`; wiring in `src/harness/cli.py`; a `kind` on `PatchRejected` in `src/harness/gate/intake.py`; new events and the `gated` outcome in `src/harness/runstore.py`.
- Consumes S5 (`prepare`, `run_baseline`, `run_gate`, `prepare_candidate`), S4 (`model_injector`, `writer_env`, `probe`, `activity`) and S3 (`sandbox_session`, `copy_out_file`, `terminate_as_exception`). No change to the S2 engine.
- New files in the run folder: `session-<k>.json` (bounded result summary per writer session). Existing: `patch-<n>.diff`, `intake-<n>.json`, `baseline.json`.
- Costs real subscription tokens in its end-to-end test; the loop logic itself is tested with a scripted session runner.
- Open risks: the refusal shape of a `claude` result is not observed; reading a prompt from stdin is not yet verified; limits are placeholder constants. See `design.md`.
- Docs to update: `docs/stories.md`, PRD §7 (steps 8 and 10: no bind mount, local baseline), and a new `docs/writer-loop-contract.md` for S7.
