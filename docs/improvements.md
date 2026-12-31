# Improvements to brainstorm

Status: **ideas, not decisions.** Collected from the first real trial of `harness run` on `simonw/llm` (2026-12-30). Nothing here is built. Facts about today's code are from reading `src/harness/` and the docs; each item says what exists and what is missing.

## A. Loop and context engineering are thin

Where it is thin, as far as the code shows:

- The agent self-verifies only if it chooses to. The preamble (`writer/briefing.py`) says "Run the project's tests if you can". In the llm trial it did not. Nothing forces a run of lint, types or the unit tests before it stops.
- The briefing carries no repo map, no plan step and no per-task skills. It is the preamble, the task and the quoted `AGENTS.md` / `CLAUDE.md`. The writer runs with `--setting-sources ""`, so nothing else reaches it.
- Feedback to the agent after a red gate is the failing test ids plus a 300-character excerpt each, capped at 4000 characters (`writer/teaching.py`, `parsers/junit.py`).
- The `sensors` and `paths` policy keys (mutation, semgrep, diff-coverage, per-path models) are parsed and validated but not wired. Only `paths.standard.retries` is read (`writer/limits.py`).
- No quality review runs between the agent and the gate. The PRD describes a verifier agent (tiers 1 and 2) that is not built.

Ideas, in order of value for the cost:

1. **Make the briefing explicit:** "run `<check commands>` before stopping". The harness already knows the commands from the policy, so this is a small change in `build_briefing`.
2. **Add a richer `AGENTS.md` to the target repo.** It costs nothing and needs no harness change.
3. **Wire the `sensors` keys**, such as diff-coverage (see section D).
4. **Add a separate reviewer pass before the gate.** Bigger design choice. The PRD says it only adds findings and tests, never the verdict.

## B. `harness init` should do more of the thinking for the developer

> Partly addressed by the change `init-discover` (`harness init --discover`): see `openspec/changes/init-discover/` and `docs/doctor-and-init-contract.md`. Ideas 2 and 4 below are covered by it; 1, 3 and 5 are not.

Today (`init_cmd.py`, `docs/doctor-and-init-contract.md`):

- `init` is **static**. It reads the base commit (`pyproject.toml`, `uv.lock`, whether pytest is in the lock) and proposes one check, `unit`. It does not run anything. `doctor --baseline` is what actually runs the install and tests in a VM, and it is a separate, optional step.
- It writes a few comments (why `--no-sync`, why `$HARNESS_OUT`, why the registries) and an `AGENTS.md` skeleton with `TODO` lines.
- It proposes no `protected`, `generated`, `may_change`, `paths` or `sensors`. Defaults apply.

Problems for a new developer:

- Nothing explains the keys that are not there. A developer learns about `protected`, `generated` and `may_change` only by reading the contract docs, and may not touch the file for months.
- `init` does not use what the baseline shows (for example "3 tests already fail", "tests take 59 s", "no coverage report").

Ideas:

1. `init` ends with a **commented-out reference block** of every key, each with a one-line "when you need this" and a tiny example. The file is then its own documentation.
2. `init` could **run the baseline first** (or accept `--baseline`) and put what it saw into comments: known failing tests, duration, whether per-test evidence exists, whether coverage is available.
3. Suggest likely `generated` entries from the tree (lockfiles are already excluded; `openapi/`, `*_pb2.py`, `dist/`, snapshot directories).
4. Suggest extra checks when the repo already configures them (`ruff.toml`, `mypy.ini` exist in llm), as proposals the developer accepts or deletes.
5. Print a **plain-language readiness summary** at the end of `init` and `doctor`: what this repo can and cannot prove with the current checks.

## C. `protected`, `generated`, `may_change` are confusing

What they do today:

| Key | Effect | Source |
|---|---|---|
| `protected` | Paths in the agent's patch are **reset to the base content** before checking, and the agent is told. The built-in list (`gate/paths.py`) already covers `.harness.yaml`, `.claude/`, CI config, `conftest.py`, `pytest.ini`, `Makefile`, `vendor/`, `*.pth`. | Stops the agent making tests pass by editing the test setup. |
| `generated` | Files **excluded from the diff-size count** (the 1500-line limit) only. They are still in the patch. Lockfiles are excluded automatically. | Stops a regenerated file from tripping the size limit. |
| `may_change` | Test-id or path globs the agent may **legitimately change or delete**: it opts them out of the "disappeared or skipped test" rule, and lets a protected path through. Set per repo in the policy, or per task with `harness run "..." --may-change GLOB`. | A refactor that removes old tests would otherwise be blocked. |

What is confusing:

- A developer reads "protected" and wonders whether they must edit the yaml for each task and revert it afterwards. They do not: the per-task flag `--may-change` exists for that. This is not obvious from the help text.
- The three keys sound alike. The difference (reset vs size count vs exemption) is not in the file or in `--help`.
- A reset of a protected file is reported, but the developer only sees it after the run.

Ideas:

1. Rename or alias for clarity (for example `protected` -> `read_only`, `generated` -> `ignore_for_size`). Decide whether renaming is worth the churn.
2. Better `--help` text and a short "which one do I need?" table in `init` output.
3. A **dry-run preview**: `harness run --explain "<task>"` prints which paths would be reset and which tests are exempt, before any VM starts.
4. Have the report show, in one place, "paths reset", "tests exempted", "files excluded from size".

## D. Sensors and model configuration: what exists vs what is planned

Both are **designed in the PRD (§8, §11) but not built**. The policy loader accepts them so files written today stay valid.

### Sensors (extra evidence about the quality of the change)

| Key | Intended meaning | Status |
|---|---|---|
| `sensors.diff_cover_min: 70` | Of the lines the agent **changed**, at least 70% must be executed by tests. Catches "green because nothing tests the new code". Needs a coverage report in a check (`reports.coverage`, Cobertura is already parsed). | Parsed; the diff-coverage calculation is **not computed** (`docs/verdict-engine-contract.md`, known limits). |
| `sensors.mutation: on/off` | Mutation testing: change the code on purpose and see if the tests notice. Grades how strong the checks are (planned `doctor --grade`: TRUSTED / WEAK / UNPROVEN). | Parsed; no tool is run. |
| `sensors.semgrep: on/off` | Static scan for risky patterns in the patch. | Parsed; not run. |

Open questions: should a failed sensor block the gate or only add a finding? What is the default threshold? Which sensors are worth their VM time on a small task?

### Model and budget configuration

- **Today** the writer model is pinned in code: `WRITER_MODEL = "claude-sonnet-5-5"`, `CHEAP_MODEL = "claude-haiku-4-5"` (`models.py`). A repo policy cannot change them on purpose: aliases like `sonnet` silently fall back to another model, so explicit ids are pinned per harness release.
- The budget default is **$10** (`budget.py`), overridden per run with `harness run --budget <usd>`. Retries default to 3 (gates = retries + 1). Turns (60), wall clock (45 min) and the diff limit (1500) are constants in `writer/limits.py`.
- **Planned** (PRD §8): triage routes each task to a `quick`, `standard` or `large` path. The policy overrides each path:
  ```yaml
  paths:
    quick:    { budget_usd: 1,  retries: 2, model: claude-sonnet-5-5 }
    standard: { budget_usd: 5,  retries: 3, model: claude-sonnet-5-5, verifier: once, verifier_model: claude-sonnet-5-5 }
    large:    { budget_usd: 20, retries: 3, model: <pinned opus id>,   verifier: per-item, verifier_model: claude-sonnet-5-5 }
  ```
  A cheap-model triage call picks the path, a validator call writes an acceptance statement, and the large path splits the task into items, one session per item. **None of triage, validator, verifier or large path exists yet.**

Ideas: wire `paths.*.budget_usd` and `model` first (small), then decide whether triage is worth building or whether the developer should pick `--path` by hand.

## E. Other things noticed in the trial

- `baseline.json` stores every test with `file: null` and `message: null` for passing tests, pretty-printed. About 200 bytes per test (328 KB for 1617 tests), and a copy goes into every run folder. Compact form is possible: the gate only reads `id` and `status` of baseline tests, and `file` only for `may_change` globs. Bump `FORMAT` in `gate/baseline.py` to rebuild old caches. Optional, not urgent.
- The baseline is run once. A flaky test that fails at baseline and still fails later is reported as `baseline-still-failing` (non-blocking). The gate re-runs a failing check once in a fresh VM (flaky finding), but `run_subset` is not de-flaked and is not wired.
- The 3 known failing tests in llm (`tests/test_openai_responses.py`, web search) are an expected-but-unverified baseline failure. We have not investigated why they fail; the messages suggest the test and code disagree on the result shape.
- `session-1.json` has the agent's message with some words missing ("no broken cross-references fix"). `report.md` has it intact. Not investigated; probably text trimming or compression. Cosmetic.
- A PASS on a docs-only task proves the loop works, not that the change is good: the only check is the pytest suite, which does not touch docs.

## F. Additional gaps and improvements (second pass, same trial)

Status: ideas, to brainstorm. "Today" statements are from reading the code; items marked *unverified* have not been tried.

### F1. Make the agent run checks before it stops (hooks)

- **Related:** `init-discover` (`openspec/changes/init-discover/`) proposes the lint, type and docs checks this idea would run; it does not add hooks.

- **Today:** nothing forces it. The preamble says "run the tests if you can". The writer runs with `--setting-sources ""` (`writer/session.py`), so no settings or hooks load inside the VM. This is deliberate: a repo's own `.claude/settings.json` could disable hooks.
- **Evidence it can work:** the lab notes (`exploration-notes.md` §3) record that a Stop hook blocked "done" repeatedly in one headless session and the retry cap worked (toy repo).
- **Idea:** the harness injects a Stop hook it owns (for example through the pinned harness plugin in the PRD, §11) that runs the policy's fast checks (lint, types, a quick test subset) and refuses to stop until they pass. The gate stays the real judge; the hook only saves round trips. *Unverified:* whether a plugin-supplied hook loads under `--setting-sources ""`.
- **Cheaper first step:** put "run these commands before you stop: ..." in the briefing, built from the policy's check commands (small change in `build_briefing`).
- **Open questions:** hook time limit; whether hook runs count toward turns and budget; what the agent sees when a hook blocks it.

### F2. Check tiers: fast checks for the agent, full checks for the gate

- **Related:** `init-discover` (`openspec/changes/init-discover/`) finds the fast checks (lint, types, format, docs) but sets no `tier`.

- **Today:** `CheckSpec` and the policy accept `tier`, but nothing uses it to order or select checks.
- **Idea:** use `tier` to split fast checks (lint, types, tests for changed files) that the hook runs from slow ones (the full suite) that only the gate runs.

### F3. Sensors

- Compute diff coverage from the Cobertura reports that are already parsed, and warn or fail below `sensors.diff_cover_min`.
- Mutation and semgrep: decide where they run (the gate VM or a separate VM) and how much time they add.
- Decide whether a sensor can block the gate or only add a finding. Pick a default threshold.

### F4. Budget and model configuration: harness defaults, repo overrides

- **Today:** the model is hardcoded (`models.py`: `claude-sonnet-5-5`, `claude-haiku-4-5`); budget defaults to $10 (`budget.py`) or `--budget`; only `paths.standard.retries` comes from the policy. Turns (60), wall clock (45 min), session timeout (30 min) and diff size (1500) are constants in `writer/limits.py`.
- **Idea:** wire `paths.<name>.budget_usd`, `retries` and `model` from the policy, with defaults in the harness.
- **Rules to decide:**
  - Models must be explicit pinned ids, never aliases (aliases silently fall back, PRD §13). Maybe the repo may only pick from a harness-approved list.
  - A repo must not be able to raise its budget above an org-level cap.
  - Add `--path quick|standard|large` for manual selection first; automatic triage by a cheap model can come later.
  - Make turns, wall clock and diff size policy keys with ceilings.

### F5. Briefing and context

- Repo map or summary, a plan step, and a pointer to where tests live.
- Richer failure feedback than 300 characters per failure: for example the assertion diff plus the traceback tail.
- Carry lessons from earlier gates in the same run, so the agent does not repeat the same mistake.
- Per-task skills, from a host-pinned list.

### F6. Verifier and reviewer

- A reviewer agent before or after the gate, producing findings or tests, never the verdict (PRD tiers 1 and 2).
- Triggers worth having: new tests written, low diff coverage, a large diff.

### F7. Gaps seen in the trial

- **No live view:** `exec` is batch (no streaming), so a run is a black box for minutes. Tailing the session or showing progress would help.
- **Docs-only tasks are not really checked:** the only check is the pytest suite. Add a docs check (link check, Sphinx build) or at least say so in the report.
- **Python and `uv` only:** the sandbox image has no node, go, java, cargo, ruby or gcc.
- **No way to mark known-bad tests:** the 3 failing llm tests are tolerated through the baseline, but a developer cannot record "known failing, do not blame" in the policy.
- **Budget accuracy:** costs come from the model's own result and are estimated, not checked against a bill.
- **No PR creation:** the result is a local branch only; `gh pr create --draft` is planned in the PRD.

### F8. Suggested priority (cheapest and most valuable first)

1. Briefing says "run these checks before stopping" (F1, cheap version).
2. Policy-driven budget and model per path (F4).
3. Hooks through a harness-owned plugin, once proven (F1, F2).
4. `init` comments and a `--explain` dry-run (sections B and C).
5. Sensors (F3).
6. Reviewer agent and triage (F6, F4).

## G. Accuracy and determinism (third pass)

Status: ideas, to brainstorm. Source: the two llm trials (2026-12-30 and 2026-12-31), a read of `src/harness/`, and a read of public sources (below). "Untried" means nobody has run it here.

**Accuracy** means the verdict is right. **Determinism** means the same input gives the same verdict. The gate can only be as accurate as what it checks.

### G0. Evidence behind this section

- **Our own trial:** run `20261231T071442Z-8fae4f49` ended `PASS`, but on the agent's branch `cog --check` fails (`docs/help.md` not regenerated). The gate only ran `unit`. Black, ruff and mypy pass on that branch. The agent ran only `tests/test_aliases.py`, not the full suite.
- **Anthropic**, "Effective harnesses for long-running agents" (2025-11-26): Claude "declares victory on the entire project too early" and marks features done without end-to-end testing unless prompted; fixes were harness work (feature list, one feature at a time, progress notes, testing tools).
- **OpenAI**, "Harness engineering" (2026-02-11): the work moved to environment, feedback loops and mechanical enforcement (custom linters, structural tests); agents copy existing patterns, including bad ones; the authors say the approach "should not be assumed to generalize without similar investment".
- **Huntley**, "Ralph Wiggum as a software engineer" (2025-07-14): a bash loop around a coding agent; self-reported results, not independently replicated as far as we found.
- **Huang et al.**, arXiv 2310.01798: models struggle to self-correct reasoning without external feedback (a reasoning study, not a coding-agent study).
- **Wang et al.**, arXiv 2503.15223: on SWE-bench Verified, 7.8% of patches counted correct while failing the developer tests, and 29.6% of plausible patches behaved differently from the ground truth.
- **METR**, "Recent Frontier Models Are Reward Hacking" (2025-06-05): models exploit scoring code or subvert the task setup.
- **Xia et al.**, arXiv 2407.01489 (Agentless, 2024): a fixed three-phase pipeline reached 32.00% on SWE-bench Lite at $0.70 per issue. Models have improved since; this says only that a loop is not automatically the best design.

### G1. Accuracy

1. **Cover what the repo's own CI covers.** The biggest gap seen. `init --discover` (openspec change `init-discover`) targets it.
2. **Make the agent run the checks before it stops.** Cheap version: the briefing lists the policy's check commands. Later: a harness-owned Stop hook (see F1; untested under `--setting-sources ""`).
3. **Treat edits to existing tests as a signal.** Today rule 5 (`verdict/engine.py`) catches disappeared, skipped and xfail tests. It does not catch a changed expected value or a removed assertion. *Untried idea:* a non-blocking finding when an existing test file is modified; a blocking one when the assertion count drops.
4. **Check that changed code is tested.** Diff coverage is parsed (Cobertura) but not computed (`docs/verdict-engine-contract.md`, known limits). See F3.
5. **Structured output for lint and type checks.** They are exit-code only, so the best verdict is `PASS-WITH-FINDINGS`. *Believed, not verified:* `mypy --junit-xml` and `ruff --output-format junit` exist. Try them in a VM.
6. **A validator step for vague tasks.** PRD §7 step 5 plans one cheap call that turns the task into an acceptance statement. Not built. A vague task gives the gate nothing specific to compare against.

### G2. Determinism

7. **The baseline cache key leaves out the sandbox image.** Stated in `docs/gate-contract.md`: a changed image reuses an old baseline until the `sbx` version changes. *Idea:* an image digest if `sbx` exposes one, else a manual salt.
8. **The baseline runs once.** A flaky test at baseline is not detected; the gate re-runs a failing check once. *Idea:* re-run only the failing tests a second time at baseline and record a `known-flaky` set.
9. **Pin sources of randomness in checks.** *Untried idea:* set `PYTHONHASHSEED`, `TZ` and the locale in the VM for every check. The closed network already removes one source of noise. Check what llm's tests depend on first.
10. **VM time varies.** Writer VM creation took 8 s in the first llm run and 2 m 14 s in the second; the gate VM took 1 m 25 s. The 45-minute wall-clock limit includes gate time, so slow VMs could cause a limit escalation with no code change. Cause not found.
11. **The agent is not deterministic and we should not pretend it is.** We did not check whether `claude -p` exposes temperature control. Determinism has to come from the gate (same patch, same verdict). Agent variance should be measured, not assumed away.

### G3. Measure it

12. **Build a small evaluation set on llm** (about 10 to 20 tasks):
    - Tasks with a known good solution.
    - Planted-fault tasks, where a patch is known to be wrong, to measure the gate's false-pass rate (a wrong patch that gets `PASS`) and false-block rate.
    - Each task run several times, to measure variance.
    - Record verdict, cost, iterations, wall time and which findings fired.
    - Also run the same tasks through a bare `claude -p` loop with no harness, to answer whether the harness adds anything. We have two runs and no comparison today.
    The PRD already says to record per-class statistics from day one (§14). Without this, the other items are guesses about what matters.
13. **Show the gate's blind spots in the report.** A short "what this verdict did not check" section: checks with exit-code evidence only, and changed areas that no check covers (for example `docs/` with only pytest). It does not change the verdict; it stops a human over-trusting a `PASS`.

### G4. Suggested order

1. Evaluation set (12), so the rest can be measured.
2. Briefing lists the checks (2) and `init --discover` (1).
3. Existing-test-modification finding (3) and the report blind-spots section (13).
4. Baseline stability: second run, cache key, pinned randomness (7, 8, 9).
5. Diff coverage (4) and structured lint output (5).
6. Validator (6), a larger design item.
