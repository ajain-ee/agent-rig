## 1. Pre-checks (short, before code)

- [x] 1.1 In a throwaway `claude` VM, confirm `claude -p` reads the prompt from stdin (`--output-format json`), including a prompt of about 40 KiB; if not, record the fallback (file plus `"$(cat file)"`) in `design.md` D5 and use it
- [x] 1.2 Reproduce a refusal or a safety stop with the cheap model (a request it should decline), record the exact JSON fields (`is_error`, `subtype`, `stop_reason`, `terminal_reason`) and update the table in `design.md` D6
- [x] 1.3 Check that a session that edits files outside `/work` or runs `git commit` in the VM still produces the expected patch against the recorded baseline SHA (write down the result)

## 2. Constants, events and the intake kind

- [x] 2.1 Add `src/harness/writer/limits.py`: gates (default retries 3), turns 60, wall clock 45 min, session timeout 30 min, diff 1,500, briefing cap 16 KiB, message cap 4,000 chars; test the values and that each is positive
- [x] 2.2 Add the events `writer.started`, `writer.session`, `writer.patch`, `loop.decision`, `loop.ended` to `runstore.EVENTS`; add outcome `gated` and reason `no-change`; update `report.md` wording for a `gated` run and the last verified iteration
- [x] 2.3 Add `kind` (`agent`, `size`, `apply`) to `PatchRejected` in `gate/intake.py` with the rule from the `patch-intake` spec; update the existing intake tests to assert the kind
- [x] 2.4 Expose the post-restore changed paths on the intake result (or confirm `changes` already is) and test the empty-patch and only-protected cases

## 3. Writer tree and local repository

- [x] 3.1 Create `src/harness/writer/tree.py`: materialise the base tree on the host, build the local `.git` (isolated git environment, fixed identity and date, `info/exclude` with the dependency directories), return the tree path and the baseline SHA
- [x] 3.2 Tests (host only): uncommitted working-tree edits are absent, exactly one commit and no remote, exclude entries present, the SHA is deterministic for the same base, no symlinks created
- [x] 3.3 Writer VM setup function: `sandbox_session` with the injector's rule and `agent="claude"`, `prepare` with the policy's install and registries, injector probe after the restart; map failures to the infra reasons
- [x] 3.4 Tests with `tests/fakesbx.py`: network rules (only the injector's), install window order, probe after restart, install failure stops before any session, no `install` means no registry rule

## 4. Briefing

- [x] 4.1 Create `src/harness/writer/briefing.py`: task, then `AGENTS.md` and `CLAUDE.md` from the base commit under "repository content" headings, 16 KiB cap with a truncation note, deterministic output
- [x] 4.2 Tests: base version used, missing files, truncation, a file that contains text imitating a harness instruction stays inside its quoted block, non-UTF-8 handled

## 5. Session runner and classifier

- [x] 5.1 Create `src/harness/writer/session.py`: build the argv (flags in the spec, `--resume`), environment from `inj.writer_env()`, prompt on stdin, timeout from remaining wall clock; return a `SessionResult` (class, session id, subtype, turns, cost, duration, message, counters before and after)
- [x] 5.2 Parse stdout as JSON before looking at the exit code; classify per `design.md` D6; timeout with and without new requests (injectable `Activity`)
- [x] 5.3 Write `session-<k>.json` through `safefs` and log `writer.session`; the message is truncated to 2,000 characters
- [x] 5.4 Tests with recorded real JSON from spike B and C (success, `error_max_turns`), empty stdout, garbage stdout, timed out with and without traffic, sandbox died; assert neither the real token nor the run secret appears in the record or the event

## 6. Patch extraction

- [x] 6.1 Create `src/harness/writer/extract.py`: run the S5 extraction script against the baseline SHA inside the VM, redirect to a file in the VM, `copy_out_file` with a size cap; refusals and copy failures become infra
- [x] 6.2 Tests with the fake adapter, plus an opt-in real-VM test: bytes equal to a diff against the base SHA (spike D check), agent moved `HEAD`, new untracked file included, `.venv/` excluded

## 7. The loop

- [x] 7.1 Create `src/harness/loop.py` with `run_loop(...)` taking the adapter, repo, run, policy, baseline outcomes, injector, a `run_session` callable and a `gate` callable (defaults are the real ones)
- [x] 7.2 Per iteration: session, classify, extract, host pre-check (`prepare_candidate`, scanner off: rejection kind, no-change, diff size), gate, decide; log `writer.patch`, `loop.decision`, `loop.ended`
- [x] 7.3 Teaching message builder: gate feedback, restored paths, retries remaining, cap and truncation note; hidden items by name only; nothing from VM output
- [x] 7.4 Decisions: green gives `gated`; same failing set as the previous red gives `ESCALATE(loop)`; no-change twice gives `ESCALATE(no-change)`; `agent` rejection retry with the `patch:<detail>` key; limits (gates, turns, wall clock including gate time, diff size before any verifier VM)
- [x] 7.5 Map every other failure to its reason: `InjectorUnreachable`, `SandboxError`, `GateInfra`, `BaselineInfra`, `CapabilityError`, `apply` and unknown rejections to `ESCALATE(infra)` with the reason text
- [x] 7.6 Scripted tests (fake session runner and gate, no VM): good first time, red then green, same set twice, different sets then limit, A-B-A stops at the retry limit, no-change once then fixed, no-change twice, rejection kinds, each session class, each limit, wall clock consumed by gates, interrupt leaves no VM (VM destroyed before the injector stops)

## 8. Wire `harness run`

- [x] 8.1 In `cli.py`, after the policy loads with checks: baseline, `model_injector`, writer VM, `run_loop`, then the outcome and report; keep an offline seam so CLI unit tests do not need `sbx`
- [x] 8.2 Wrap in `terminate_as_exception()`; on any escalation the run still writes `run.ended` and `report.md`; the report lists iterations, decisions and the reason text
- [x] 8.3 Update `test_cli` for the new ending; add tests for exit codes (`gated` is 0, escalations 1)

## 9. End to end (opt-in, real `sbx`, real `claude`, costs tokens)

- [x] 9.1 Test: a small repo, a good task ends `gated` with a stored patch that applies to base and no VM left
- [x] 9.2 Test: a seeded task that cannot pass (a check that always fails) ends `ESCALATE(loop)` and the report names the repeated failing set
- [x] 9.3 Test: an instruction that makes the agent change nothing ends `ESCALATE(no-change)` after one nudge
- [ ] 9.4 Run once on the Gatehouse repo, record time, cost, turns and any non-allowlisted path the injector denied (`Activity.denied`); update `design.md` open questions 2, 3, 4 and 6

- [x] 9.5 Persist `gate-<n>.json` for every gate and return the last green gate's record in `LoopOutcome` (added after review for S7)

## 10. Docs

- [x] 10.1 Write `docs/writer-loop-contract.md` for S7: `gated`, the last verified iteration, `session-<k>.json` fields, events, reasons, limits
- [x] 10.2 Update `docs/stories.md` (S6 text), PRD §7 steps 8 and 10 (no bind mount, local baseline, extraction against it), and add the direct-route note (D16) to `docs/model-injector-contract.md`
