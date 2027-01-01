# agent-rig PRD (v0.8, after the `sbx` spike, a full review and Spike 2 items 2, 3, 7)

Status: **draft for review. Supersedes v0.6** (v0.7 fixes trust-model gaps and contradictions found in review: patch extraction, host-built branch, hidden-check handling, baseline key, rule order, language-neutral subset runs, settings sources, pilot cost measurement). Earlier: v0.5 was the architecture reset; the reasons for each change are in `exploration-notes.md` §10, and the spike results are in §13 and `exploration-notes.md` §11).
Basis: lab experiments (one model, few runs), outside reading, a design review, and a weakness review of v0.4. Evidence status is marked throughout: **Tried** means we ran it; **Untested** means exactly that. The `sbx` spike ran on Dec 24 (v0.57.0, macOS 26.2, Apple silicon, personal Docker account); its results are in §13. OpenShell was tried and was not usable on macOS.

## 1. What we are building, and why it should beat plain Claude Code

A **local autonomous coding harness** for Claude Code. You run `harness run "task"` in a repo. The harness picks a path sized to the task. It briefs the agent, lets the agent work in an isolated microVM, verifies the result in a second, fresh microVM with checks the agent cannot touch, and loops on failure within hard limits. Every run ends in exactly one of two outcomes:

1. **A PR-ready branch with evidence** (verdict `PASS` or `PASS-WITH-FINDINGS`), or
2. **`ESCALATE`, with a reason.**

There is no third outcome. A failed check after the retry limit is an escalation with `reason=limit`, never a quiet stop.

| You want | Plain Claude Code | agent-rig adds (hypotheses until the §14 comparison runs) |
|---|---|---|
| Autonomy | You watch, nudge and re-run | A host-driven loop. The verdict comes from outside the agent, and you are pulled in only for exceptions |
| Security | Runs on your machine with your secrets | A microVM per run, credentials injected by a proxy (never inside the VM), a network allowlist |
| Cost planning | Opus on a typo fix | Triage routes each task to a quick, standard or large path, with per-path budgets |
| Efficient path | You decide how to run it | Cheap checks first, a cached baseline, the verifier agent only when it earns its cost |
| Accuracy | "Tests pass" as told by the agent | A baseline comparison, re-running the old tests against the new code, hidden checks, flake detection |
| Quality | Whatever the agent writes | Diff coverage, secret scan, optional mutation testing, and findings at the top of the PR |
| Getting started | Learn prompting, context and hooks yourself | A pinned harness plugin with skills, subagents and a lean briefing already set up |

v1 is **local and supervised**: a human reviews every PR. Unattended or CI operation is earned per task class from recorded evidence, and is not a v1 goal.

## 2. Problem

- Agents declare victory early, or finish with broken builds and weakened tests.
- "Green" often means little: AI-written tests share the writer's blind spots, and checks that already failed or are flaky make the gate untrustworthy.
- Long tasks rot across context windows; context bloat makes them slow and expensive.
- Simple tasks get expensive treatment: a large model, a long session, a full review.
- Running an agent on a real machine exposes secrets, the network and files.
- Failures are invisible: nobody can see what was tried, skipped, or how much each step cost.

## 3. Goals and non-goals

**Goals**
- A trustworthy completion signal computed on the host from raw check output.
- Safe local execution: a microVM boundary, no credentials in the VM, egress allowlisted.
- Right-sized cost: triage plus per-path budgets; real dollar caps when using an API key.
- Zero-config first run; more rigour when the repo opts in.
- Language-neutral core: it knows exit codes, JUnit XML and coverage XML, never pytest/npm/Maven.
- Visible failure: every run writes a report, even an escalation.

**Non-goals (v1)**
- CI / dark-factory operation, ticket intake, queues, parallel runs.
- Clients other than Claude Code.
- A custom agent framework, a custom sandbox, or custom container images. The one small piece of credential plumbing we do own is the host-side model injector (§6), because `sbx` cannot inject a subscription token.
- Promoting any task class to unattended operation.
- Multi-agent orchestration beyond the writer, an explorer subagent, and an advisory verifier agent.

## 4. Principles

1. **Agents propose, the host decides.** The verdict is computed in the host process from raw artifacts. No agent-writable file decides anything.
2. **The core protects the verdict and learns from runs; the repo supplies everything language-specific.**
3. **Policy comes from the base commit.** Policy changes are reviewed commits.
4. **Compare against the baseline.** A check result means something only relative to the same check on the base commit.
5. **Absence of evidence is a failure.** A check that did not run, or produced no parseable result, escalates.
6. **HITL for exceptions only:** stuck or looping, cannot validate the ask, budget, infrastructure. Everything else goes in the report.
7. **Basic by default, advanced by choice.** It works with no config, and the report says what each missing piece blocks.
8. **Build on primitives, don't re-implement.** Use Claude Code (headless mode, resume, plugins, subagents, OTel) and `sbx` (microVM, own Docker daemon, network policy) first. Credential handling for the model API is the exception (§6). We write code only where no primitive exists.
9. **State lives outside the agent's context** (git, run store, ledger).

## 5. Users and first run

- **Developer (primary):** runs tasks, reviews branches and reports.
- **Repo owner:** approves policy and hidden checks; may be the same person.
- **Reviewer:** reads findings, decides on merge.

**First-run journey (target once set up).** One-time setup is longer than five minutes: Command Line Tools if outdated, `brew trust docker/tap` and `brew install docker/tap/sbx`, `sbx login`, `sbx policy init deny-all`, creating and storing the Claude token (`harness credential set`, which runs `claude setup-token` for you), and a first image download (about 90 s in the spike). `harness setup` should check each of these and canary-call every model the harness uses. (S3 ships the `sbx` checks; the credential check and the model canary arrive with S4, because a canary only proves something through the injector.) Then:
```
brew install docker/tap/sbx && <install harness>
cd my-repo
harness run "add rate limiting to /login"
  → triage: standard path, budget $3
  → baseline: 412 tests, 2 already failing (excluded), checks INFERRED from pyproject.toml
  → writer … gate red (3 tests) … retry … gate green
  → verdict PASS-WITH-FINDINGS · cost $1.84 · branch harness/rate-limit-login
  → report: ~/.harness/runs/<id>/report.md
```

## 6. Architecture

```
┌─ HOST · trusted ─────────────────────────────────────────────────────────────────────┐
│  harness CLI                                                                         │
│   ├─ Policy loader ……… reads .harness.yaml from the BASE commit (git show)           │
│   ├─ Triage ………………… cheap model picks path: quick | standard | large                 │
│   ├─ Validator ……………… cheap model: can this ask be checked? → acceptance statement     │
│   ├─ Briefing builder … task + acceptance + spec scenarios + AGENTS.md + notes       │
│   ├─ Orchestrator …… drives the loop, enforces limits, owns run ID                   │
│   ├─ Verdict engine …… parses JUnit/coverage/exit codes, compares to baseline        │
│   ├─ Budget meter ……… caps each session at the budget left; ESCALATE(budget)        │
│   ├─ Run store ………… ~/.harness/runs/<id>/  (run.jsonl, report.md, patch.diff)      │
│   ├─ PR builder ………… local branch (+ gh pr create --draft with --pr)               │
│   └─ Sandbox adapter … 5 core operations + capabilities ── sbx │ openshell │ k8s       │
│                                   │                                                  │
│          ┌────────────────────────┴──────────────────────────┐                       │
│          ▼                                                   ▼                       │
│  ┌ WRITER sandbox (untrusted) ─────────┐     ┌ VERIFIER sandbox (fresh per gate) ──┐ │
│  │ worktree on branch harness/<slug>   │     │ clean checkout of BASE commit       │ │
│  │ Claude Code (pinned version)        │diff │ + git apply patch.diff              │ │
│  │ + harness plugin (pinned)           │────▶│ protected paths restored from base  │ │
│  │   skills · explorer · verifier      │     │ deps from lockfile                  │ │
│  │ no credentials                      │     │ own Docker daemon (testcontainers)  │ │
│  │ egress: our injector + registries   │     │ declared + hidden checks            │ │
│  └─────────────────────────────────────┘     │ writes $HARNESS_OUT/*.xml           │ │
│                                              └────────────────┬────────────────────┘ │
│  Host injector (ours): holds the OAuth token · sbx proxy: egress allowlist           │
│                                                               │ copy out raw files   │
│                                                               ▼                      │
│                                                       Verdict engine (host)          │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

- **The host drives the loop.** When the writer session ends, the host builds the patch, runs the gate in a new verifier sandbox, and either finishes or resumes the session (`--resume <id>`) with a short teaching message. No hook has to reach the host over a network.
- **Only a diff crosses from writer to verifier.** It is applied to a clean checkout of the base commit. Dependency caches are filled from the base lockfile, never from the writer.
- **The verdict engine reads raw files** copied out of the verifier after the checks finish. Their meaning is decided on the host.

**Sandbox adapter.** The orchestrator uses five core operations: **create, exec, copy in, copy out, destroy**. Real use needs a few more that `sbx` supports, all on the same interface: `state`, `policy_log`, `list_names` and `destroy_prefix` (to find and remove orphaned VMs), and per-VM network rules passed to `create`. Each backend is a small adapter that also declares its capabilities. The adapter reports `run_state` from facts (in-VM `timeout`, the kernel boot id read before and after each exec), never from exit codes, and copies out only named files, verified on the host (`docs/sandbox-adapter-contract.md`).

| Operation | `sbx` (v1 default) | OpenShell (later) | k8s agent-sandbox (later) |
|---|---|---|---|
| create | `sbx create` | sandbox create (SDK) | `SandboxClaim` from a template |
| exec | `sbx exec` | exec (SDK) | pod exec |
| copy in | mount / `--branch` | copy | `kubectl cp` |
| copy out | copy | copy | `kubectl cp` |
| destroy | `sbx rm --force` | delete | delete claim |

| Capability | `sbx` | OpenShell | k8s + gVisor | k8s + Kata |
|---|---|---|---|---|
| Own kernel | **yes (tried)** | unverified | no (user-space kernel) | yes |
| Docker inside (testcontainers) | **yes (tried: 1,127 Gatehouse integration tests)** | unverified | limited | yes |
| Credential injection | API key: documented, untested. **Subscription token: no in v0.57.0; use our host injector** | yes (unverified) | needs a gateway | needs a gateway |
| Egress allowlist | yes | yes | NetworkPolicy | NetworkPolicy |

The backend is chosen with `--sandbox` or the `sandbox:` key in policy. If the repo needs a capability the backend lacks, the run ends `ESCALATE(infra)` with the missing capability named; it never runs with a weaker gate. v1 ships only the `sbx` adapter. OpenShell is added if `sbx` isn't approved or once OpenShell reaches 1.0; k8s is added for the dark factory.

**Fallback** if the spike (§13) rejects `sbx`: plain Docker containers, `sandbox-runtime` (srt) for the network allowlist, and a host-managed test database. The verifier-database risk returns in that case.

**Host components added by the spike:** a **model injector** (S4 built it in-process, one per run) with its own requirements: listen on loopback only, accept only requests carrying a per-run secret (which can double as the writer's "fake token"), forward only to `api.anthropic.com`, use a random port opened for that one sandbox, and read the real token from the OS keychain or a protected file (not a repo `.env`). Its lifecycle belongs to the orchestrator: start before the writer, stop after, treat "injector unreachable" as `ESCALATE(infra)` after a timeout, because Claude hangs instead of failing.

**Credential path (decided by the spike).** `sbx`'s built-in injection did not work for a subscription token in v0.57.0 (§13). The writer therefore gets a **fake token** and `ANTHROPIC_BASE_URL` pointing at a small **host-side injector** that holds the real token and forwards only to `api.anthropic.com`. The sandbox reaches the injector through a single policy rule (`localhost:<port>`); every other host port stays blocked. The real token never enters the VM. API keys are not supported in v1 (S4 decision: only a subscription token; the pilot uses a subscription and there was no key to test). The injector swaps the value of the `Authorization: Bearer` header and passes every other header through; `claude` already sends `anthropic-beta: oauth-2025-04-20` itself (S4 spike). Authentication through the injector works with any settings sources (Spike 2 item 3); the earlier "Not logged in" came from the direct path through `sbx`'s own proxy.

**Settings sources (decided by Spike 2 item 3, *tried*).** The writer runs with `--setting-sources ""`. Against a hostile repo `.claude/settings.json` (env, `apiKeyHelper`, `disableAllHooks`, its own hook, `ANTHROPIC_BASE_URL`): under `""` all of it is ignored, authentication through the injector works, and the harness plugin's hook ran while the repo's did not. Under `project,local` or the default, the run broke, the plugin hook was disabled and traffic was redirected. So **`project,local` is never used**, and no explicit `--settings` file is needed. Consequences: (1) the repo's own `CLAUDE.md` is not read, so repo guidance reaches the agent only through the briefing (§11); (2) a hostile `.mcp.json` server did not start in one test, which is encouraging but not proven. Network deny-all plus one injector port still bounds the blast radius.

## 7. The run

Command lines show the shape of each step. The spike confirmed the flags it exercised; flags marked † are still unverified.

**Preparation (host only)**

1. **Start the run.** Generate the run ID on the host, record the base SHA (`git rev-parse HEAD`), and create `~/.harness/runs/<id>/`.
2. **Load policy from the base commit** (`git show <base>:.harness.yaml`). Edits in the working tree are ignored. If the file is missing, infer checks from manifests and label them INFERRED (§9).
3. **Check capabilities.** Compare what the adapter supports with what the repo needs. A missing capability → `ESCALATE(infra)`.
4. **Triage.** One cheap-model call (`claude -p --model claude-haiku-4-5 --output-format json`) with the task, a repo summary and the likely change size returns a path and budget. `--path` overrides it.
5. **Validate the ask.** One cheap-model call returns a one-paragraph acceptance statement, used in the briefing and the report. It escalates `ESCALATE(cannot-validate)` if the task contradicts the spec, names files or behaviour that don't exist, or nothing could check it.

**Baseline (verifier sandbox, cached)**

6. **Baseline run**, skipped if `(base SHA, policy hash, hidden-checks hash, sandbox image/tool versions)` is cached:
   ```
   sbx create --name v-<id>-base <clean checkout of base>
   copy in ~/.harness/hidden/<repo>/                 # hidden checks are baselined too
   sbx exec v-<id>-base -- <each check command>      # writes $HARNESS_OUT/*.xml
   copy out $HARNESS_OUT ; sbx rm --force v-<id>-base
   ```
   The host records tests that already fail (declared and hidden) and the check durations in `baseline.json`. Tests failing at baseline never count against the agent and are listed in the report. Retry feedback never quotes hidden-check output beyond the scenario name.

**Writer (writer sandbox)**

7. **Build the briefing:** task, acceptance statement, matching OpenSpec scenarios, `AGENTS.md`, failure notes for the touched areas, within a size cap.
8. **Create the writer sandbox** (S6, built): `sbx create --name harness-<run>-writer claude` with no mount. The host copies in the base commit's tree plus a one-commit local `.git` and runs the install window as the gate does; the branch `harness/<slug>` is built on the host by S7. *(Replaces the bind-mount `--branch` form after S6's spikes.)*
9. **Writer session.** The host streams events; the live meter is advisory only (it undercounts output tokens) and the budget decision uses the final result's cost:
   ```
   sbx exec w-<id> -- claude -p "<briefing>" \
     --model <path model> --output-format stream-json --verbose \
     --setting-sources "" \                                         # tried: ignores repo settings (§6)
     --plugin-dir /harness/plugin \
     --max-turns <n> --max-budget-usd <usd> --permission-mode bypassPermissions
   ```
   The session ends when the agent says it's done, or the host kills it on a limit. The host saves `session_id`.

**Gate (a fresh verifier sandbox every time)**

10. **Extract the patch** (S6): the same command run against the recorded local baseline commit instead of `<base>` (byte-identical, measured), written to a file and read out with `copy_out_file`. Staging first is required: a plain `git diff <base>` omits untracked files, which would drop new tests and new modules. The patch comes from an untrusted VM, so the host rejects it (`ESCALATE(infra)` with the reason) if it contains symlinks, submodule changes, mode changes to executables outside declared paths, or paths outside the repo root. The host runs gitleaks on the patch and computes the diff size, excluding lockfiles and declared generated files.
11. **Run the gate:**
    ```
    # host: apply patch.diff to a temporary git index, reject symlinks / submodules / odd paths / exec bits,
    #       restore protected paths in that index, scan with gitleaks, write the resulting tree as plain files
    sbx create --name harness-<run>-verifier-<n>      # no workspace mount
    copy the whole tree into an EMPTY /work ; chown to the exec user   # sbx cp merges and keeps the host uid
    open the window (registries only) ; run `install` ; revoke ; RESTART the VM ; probe: registries unreachable
                                                      # install may also `docker pull`; removing a rule does not close
                                                      # open connections (S5 Spike 1), the restart does
    copy in ~/.harness/hidden/<repo>/                 # hidden checks, verifier only, only after the window is closed
    run checks with the network closed                # → JUnit / coverage XML
    for each check with a `run_subset` template (§8): run the base version of the
      changed test files against the new code          # the core never guesses what a test is
    copy out $HARNESS_OUT ; sbx rm --force v-<id>-g<n>
    ```
12. **Verdict engine (host)** applies these rules, in order, to the copied-out files only:
    1. A missing exit code or an unparseable declared report → `ESCALATE(infra)`.
    2. **Flake pass first:** every failing test or check is re-run once. If it then passes, it is a flaky finding and is not red and doesn't count toward "same failure".
    3. A new failure compared with baseline (declared or hidden checks) → red.
    4. The base version of a test fails against the new code (only for checks that declare `run_subset`) → red, unless covered by `may_change`.
    5. A test that disappeared, or became skipped or `xfail`, compared with baseline → blocking finding, unless covered by `may_change`.
    6. A secret in the patch → blocking finding. Diff coverage below the threshold → finding.

    **Degradation:** a check with no declared report (typical for INFERRED checks) is compared by exit code only. Rules 4 and 5 are then unavailable for it, and the report says so as a finding ("per-test comparison unavailable").

**Loop**

13. **If red:**
    - The same set of failing test IDs (or the same failing check, for checks without a report) as the previous gate → `ESCALATE(loop)`.
    - A retry, turn, budget or wall-clock limit, or the diff size limit, is hit → `ESCALATE(limit)` or `ESCALATE(budget)`.
    - Otherwise, resume the session with a short teaching message and go back to step 10:
      `sbx exec w-<id> -- claude -p "<failing tests, short excerpts>" --resume <session_id> …`
      Hidden checks are named by scenario only, never by their code.
14. **If green, run the verifier agent according to the path.** Quick: skip it. Standard: once. Large, or when a trigger fires (new tests written, a check graded WEAK, low diff coverage, a big diff): a deeper review.
    ```
    sbx create --name v-<id>-review <clean checkout of base> ; copy in patch.diff ; git apply patch.diff
    # NO hidden checks are copied in; model access goes through the injector, same --setting-sources "" as the writer
    sbx exec v-<id>-review -- claude -p "<diff + spec scenarios + check results>" --model <verifier model> --agent verifier
    ```
    The verifier model is set per path (§8; default `claude-sonnet-5-5`). It writes spec tests and findings. Its tests are extracted as a second patch and run through a **new gate sandbox with the same rules**; it never decides the verdict. A spec violation confirmed by one of its tests is a blocking finding. The review sandbox is destroyed afterwards.

**Finish (host)**

15. **Final verdict:**
    - `PASS`: green, with no findings or only minor ones (lockfile or build-config change, opted-in protected path, missing secret scanner; all still listed in the report).
    - `PASS-WITH-FINDINGS`: green, with any other non-blocking finding (flaky test, weak check, skipped or disappeared test, low diff coverage, unverified claim).
    - `ESCALATE(blocking-finding)`: any blocking finding.
16. **Outputs.** The **host builds branch `harness/<slug>`** by applying the last verified `patch.diff` (after protected paths are restored) onto the base commit: it re-runs the gate's intake, checks that the tree equals the gated tree, and commits with git plumbing (no checkout; `HEAD`, the index and the working tree are never touched; a taken name gets the run ID as a suffix). An escalation gets no branch. The VM's own commits and `.git` are never used, so the branch is exactly what was gated. `report.md` leads with findings, then gates, cost, time, what was restored and what the agent said it couldn't verify. `run.jsonl` holds the events and OTel data. With `--pr`: `gh pr create --draft --body-file report.md`. Then `sbx rm --force w-<id>`.

**Large path.** At step 7 the harness splits the OpenSpec change into items. Steps 8–13 run once per item in a fresh session; the harness commits after each green item and sets item status from gate results, never from the agent's claims. Steps 14–16 run once at the end.

**Escalation reasons:** `cannot-validate`, `limit`, `loop`, `budget`, `infra`, `blocking-finding`, `no-checks`, `host-not-approved` (a host the policy needs is not in the host catalog, `docs/host-catalog-contract.md`), `bad-policy` (the base commit's `.harness.yaml` exists but cannot be read or fails validation, such as an unknown key). Every escalation writes a report.

## 8. Interfaces (sketches, names tentative)

**`.harness.yaml`** (read from the base commit; every key optional)
```yaml
sandbox: sbx                          # sbx | openshell | k8s; --sandbox overrides
checks:
  - id: unit
    run: "uv run pytest -q --junitxml=$HARNESS_OUT/unit.xml --cov --cov-report=xml:$HARNESS_OUT/cov.xml"
    reports: { junit: unit.xml, coverage: cov.xml }
    run_subset: "uv run pytest -q {files} --junitxml=$HARNESS_OUT/old.xml"   # optional; enables rule 4
    tier: 0
  - id: lint
    run: "uv run ruff check ."
    tier: 0
network: { registries: [pypi.org, files.pythonhosted.org] }
protected: [extra/paths/**]          # added to the defaults in §12
generated: [src/api/openapi/**]       # excluded from diff size
may_change: []                        # repo-wide; tasks can add their own
paths:                                # override per-path defaults
  quick:    { budget_usd: 1,  retries: 2, model: claude-sonnet-5-5 }
  standard: { budget_usd: 5,  retries: 3, model: claude-sonnet-5-5, verifier: once, verifier_model: claude-sonnet-5-5 }
  large:    { budget_usd: 20, retries: 3, model: <pinned opus id>,   verifier: per-item, verifier_model: claude-sonnet-5-5 }
sensors: { diff_cover_min: 70, mutation: off, semgrep: off }
```

**Check contract.** A check is a command run in the verifier VM. Required: an exit code. Optional: JUnit XML and Cobertura/LCOV coverage written under `$HARNESS_OUT`, and a `run_subset` command template (`{files}` = changed test files from base) that the repo owns. The core parses only these formats and never decides what a test file is.

**Task input.** Free text, or `--spec <openspec change>`. Optional flags: `--path`, `--may-change <glob>`, `--budget`.

**Run store.** `~/.harness/runs/<run-id>/`: `run.jsonl` (events, OTel export, per-gate results), `report.md`, `patch.diff`, `baseline.json`. It lives outside the repo; retention defaults to 30 days; `harness gc` deletes old runs.

**CLI**

| Command | What it does |
|---|---|
| `harness run "<task>"` | Runs a full task (§7). Flags: `--path quick\|standard\|large`, `--spec <openspec-change>`, `--may-change <glob>`, `--budget <usd>`, `--sandbox sbx\|openshell\|k8s`, `--pr` |
| `harness init` | Inspects the repo and proposes `.harness.yaml` and an `AGENTS.md` skeleton (built, S9; Python with uv only; prints by default, `--write` never overwrites) |
| `harness doctor` | Readiness: what is missing on the machine and in the repo, with fixes; `--baseline` proves the install and checks in a VM (built, S8). **Grading** the checks (TRUSTED / WEAK / UNPROVEN, using mutation tools where a template exists) is the later `doctor --grade`. |
| `harness report <id>` | Opens the report for a run |
| `harness runs` | Lists runs with verdict, cost and duration |
| `harness gc` | Deletes runs older than the retention period |
| `harness setup` | One-time machine check: sandbox backend installed and logged in, `deny-all` set, a create/run/destroy smoke test, leftover VMs. S4 adds the credential check and model canary |

Everything generated is a **proposal a human commits**.

## 9. Repo contract and levels

| Level | The repo provides | Unlocks |
|---|---|---|
| **Inferred** | nothing | Checks inferred from manifests (`package.json` scripts, `pyproject`, `go.mod`, `Makefile`, `pom.xml`) and proved by the baseline run. Labelled INFERRED. Exit-code comparison only: no per-test rules, diff coverage or old-tests check (§7 degradation). Supervised runs only. |
| **Declared** | `.harness.yaml` with checks, reports and optionally `run_subset` | Full gate rules, diff coverage, the old-tests-against-new-code check (where `run_subset` is declared), task paths |
| **Hardened** | + hidden checks, mutation or `doctor` spot-checks graded TRUSTED, OpenSpec scenarios | Evidence toward future unattended classes |

Inference uses a fixed table of manifest → candidate command. Language knowledge lives in that table and in optional templates, not in the gate. If no check can be inferred, the run ends `ESCALATE(no-checks)` with a readiness report that says what to declare. There is no "no gate" mode, since it would be a third outcome.

**Readiness** says in plain words what each gap blocks ("no coverage report → diff coverage unavailable; new code may be untested"). Repos that are hard to harness (no tests, hardcoded test infrastructure, generated code) are named as such.

## 10. Cost and the efficient path

**Triage** (cheap model, one call) reads the task, a repo summary and the size of the likely change, then picks a path. The user can override with `--path`.

| Path | When | Shape |
|---|---|---|
| quick | small, local, well-tested area | one session, Tier 0 only, small budget |
| standard | typical feature or fix | short plan then implementation; Tier 1 verifier once after green |
| large | multi-area, or an OpenSpec change with many tasks | **task ledger:** items from the spec, one fresh session per item, the harness sets item status from gate results, a commit after each green item |

**Verifier tiers:** Tier 0 is the deterministic checks, on every gate. Tier 1 is the verifier agent (fresh context, model set by `verifier_model`, brief = diff + spec scenarios + check results) writing spec tests, once after green. Tier 2 is a deeper review, only on triggers: new tests written, diff coverage below threshold, a check graded WEAK, a large diff, a risky path. The verifier agent never runs on every retry.

**Budgets by auth mode:**
- **API key:** a real dollar cap (`--max-budget-usd` on each session; *tried* in the spike, with the caveats below), plus the host reading the final result's cost across separate sessions and killing the VM on a breach. Report cost is exact once checked against a real bill.
- **Budget behaviour (tried):** `--max-budget-usd` and `--max-turns` both stop the run (`error_max_budget_usd`, `error_max_turns`). The budget is checked per turn, so a cap below one turn's cost overshoots (a $0.006 cap stopped at $0.0166); caps are meaningful only above one turn. A session's cost is **cumulative across `--resume`** (tried 2026-12-30: three-session chains, text and tool use; each step equals that call's own usage), so the host takes the latest total per `session_id` and sums only across separate conversations such as the large path's per-item sessions. `--max-budget-usd` caps **one call**, not the conversation (a resumed call with a cap below the chain total still ran 7 turns), so the host passes `budget - spent` to each session. The live meter built from stream events undercounts output tokens (67 vs 490 in the final result), so the host uses the **final result's cost**, not a sum of stream events. Whether reported costs match a real bill is unverified, so subscription cost stays *estimated*.
- **Subscription token:** turn and token caps; report cost is labelled *estimated*. The terms for automated use must be confirmed before a team pilot (§16).

**Subscription token:** held by our host injector, never in the VM (*tried*, §6). **API key:** not supported in v1 (S4).

**Speed levers:** a cached baseline, cheap checks first, changed tests first (repo-chosen tools such as pytest-testmon), warm dependency caches from the base lockfile.

## 11. Context and memory

- **Harness plugin (pinned, versioned with the harness):** skills for planning and testing, an **explorer subagent** on a cheap model (keeps the main context small), and the **verifier subagent**. It is loaded explicitly with `--plugin-dir`. Whether a repo's own `.claude/` settings can disable it depends on the `--setting-sources` decision in §6 (lab with `user`: *tried*; with `project,local`: *untested*). No third-party skills by default; others come only from a host-pinned list.
- **Briefing:** task, acceptance statement, relevant OpenSpec scenarios, `AGENTS.md` (short map with pointers), failure notes for the touched areas. It has a size limit. MCP tools (codegraph, Serena) are offered only if the repo already has them. **Repo guidance:** because `--setting-sources ""` stops the repo's `CLAUDE.md` loading (§6), the briefing must carry the repo's guidance explicitly (host reads `CLAUDE.md`/`AGENTS.md` from the base commit and quotes it into the briefing, within the size cap).
- **Progress file:** written by the agent, stored by the harness, passed into the next session **quoted as untrusted notes**, never as instructions.
- **Repo memory:** failure notes, each naming its prevention check. Proposed by the harness from escalations, approved by the team.

| Scope | Content | Owner |
|---|---|---|
| Run | progress notes, gate history | agent writes, harness stores |
| Repo | `AGENTS.md`, specs, failure notes, hidden checks (outside the repo) | team approves; harness drafts |
| Harness | run store across tasks, per-class statistics | harness |

## 12. Security model

**Defended against (v1):** a sloppy or over-eager agent; an agent that tampers with tests, policy or the test runner; prompt injection aiming at credential theft or arbitrary network use; a hostile repo escaping a container (the microVM has its own kernel).
**Not defended against (v1):** hypervisor escapes; misuse of model quota within the budget; content leaving through the model API itself (code is sent to Anthropic by design); domain fronting or other abuse of an allowed host (the `sbx` proxy decrypts TLS, which helps, but it only checks the hostname and rules we configure); and use of the model token during a run (our injector holds it; the budget cap and a per-run secret limit what a compromised writer can spend).

**Controls**
- A microVM per writer and per gate (`sbx`). The VM could not see `/Users` or a sibling file outside the mounted folder (*tried*). **How the repo is mounted is still open:** the spike used a read-write bind mount, so files written in the VM appeared on the host, and a bind-mounted `.git` could be altered by the agent. See *Spike 2* (§13); the intended answer is `sbx create --clone` (private in-VM clone, host repo read-only), which is untested. Whatever the mount, the host never trusts the VM's `.git`: it takes only `patch.diff` (§7 step 10) and builds the branch itself (step 16).
- **Model credential:** the real token stays on the host in our injector; the VM holds a fake. *Tried* (headless `claude -p`, `--resume`, a scan of the VM found no real token; with the injector stopped the call hung and failed). The injector must still be hardened: listen on loopback only, require a per-run secret, forward only to `api.anthropic.com`, random port.
- **Network:** global policy `deny-all`, opened per sandbox for exactly what the run needs. The Claude kit pre-allows `api.anthropic.com` and a few related hosts, which carries no credential but is still a path out. The policy log (`sbx policy log`) records allowed and blocked hosts and feeds the run report.
- **Install window (S5, *tried* on `sbx` v0.57.0).** Dependencies and container images are fetched in a short per-VM network window (registries only), then the rules are removed **and the VM is restarted**, because an open connection survives rule removal. Checks run with the network closed; hidden files enter only after the window is closed. A repo may vendor private wheels (they are installed from `vendor/`, a protected path). Private git dependencies that are not vendored fail the baseline install cleanly: no credential is ever passed into a VM.
- **Dependencies and other secrets:** prefer resolving dependencies on the host from the lockfile and giving the VM the result (cache, template or vendored wheels) so no registry credential enters the VM. If a run must fetch from a private registry (e.g. JFrog), use a host-side proxy of the same kind as the model injector, with a read-only scoped token. `sbx`'s own registry credentials (container registries) and custom secrets are documented but untested by us; the custom-secret test failed.
- **Protected paths, by default** (restored from base before each gate and reported): `.harness.yaml`, `.claude/`, CI configs, test-runner config (`pytest.ini`, `conftest.py`, `jest.config.*`, `vitest.config.*`, …), `sitecustomize.py`, `*.pth`, `package.json` `scripts`, and build files (`Makefile`, `build.gradle`, `pom.xml` plugins). A task can opt in to a specific path with `--may-change`; that becomes a reported finding.
- Hidden checks live in `~/.harness/hidden/<repo>/` and are copied into the verifier VM only. Retry feedback names the failing scenario, never the check's code.
- gitleaks runs on every patch; a secret in the diff is a blocking finding.
- All host-side file operations refuse symlinks and agent-chosen paths. Run IDs are generated by the host (fixes the lab's path-traversal bug).
- Model and Claude Code version are pinned per harness release. Agent-session errors and refusals are hard stops, not "gate red".

**Org approvals needed before a team pilot:** `sbx` on the target machines; Anthropic API terms for automated use, or subscription terms; a statement on client-code confidentiality (which repos may be sent to the model API).

## 13. v1 scope and build order

**v1 MVP (must work first, in this order):** `harness setup`; `harness run` with the host-driven loop; writer and verifier microVMs; the model injector; baseline; gate rules (§7); protected paths; limits (turns, wall clock, retries, diff size, budget cap); run store and `report.md`; a local branch. Checks come from `.harness.yaml` or manifest inference.
**v1, after the MVP loop works:** triage with the quick and standard paths, the validator, briefing and progress file, hidden checks, the harness plugin, `gh pr create --draft`, `init`, `doctor`, diff-cover and gitleaks.
**v1.5:** the large path with the task ledger, the Tier 2 verifier review, per-class statistics.
**Later:** CI profile, second reviewer model, promotion to unattended, backtests from git history, skill A/B tests, `sync`, language templates beyond Python/TS, mutation-testing templates, an independent cost meter (e.g. LiteLLM) if stream-json usage proves unreliable, OpenShell and k8s adapters.

**Build order**
0. **Spike (done Dec 24).** Results against the exit criteria:
   - Headless `claude -p` and `--resume` from the host through `sbx exec`, without a TTY: **passed** (about 3–5 s per call, about $0.02–0.08; JSON output). `sbx`'s "sandbox started" notice goes to stderr, so the host must read stdout and stderr separately to keep stdout clean JSON.
   - A verifier VM runs Gatehouse's tests including testcontainers with no host socket: **passed** (588 unit tests in 21 s; full integration suite 1,127 passed in 4 m 19 s, close to host Docker).
   - Credential never readable inside the VM: **passed only with our own host injector** for the subscription token. `sbx`'s built-in secrets did not work for it in three tries (§6, §16). API keys are not supported in v1 (S4).
   - Registry allowlist: **passed** for Docker Hub and PyPI (per-sandbox rules; the policy log names missing hosts). Not tried: `npm`, a private registry.
   - `--max-budget-usd` and stream-json usage accuracy: **passed with caveats** (Spike 2 item 7, below).
   - VM creation under 30 s: **passed** (about 5 s with a cached image; 88 s the first time including a 218 MB download; exec 0.2 s, stop/start about 3.5 s).
   - Overall: `sbx` accepted as the v1 backend; the fallback in §6 is not needed.
1. **Loop:** `run`, baseline, verifier VM, gate rules, verdict, report, run store.
2. **Efficient path:** triage, paths, budgets, the harness plugin, briefing.
3. **Polish:** `init`, `doctor` with sensors, PR builder.

**Spike findings to build on** (`sbx` v0.57.0; see also `exploration-notes.md` §11)
- **Setup needs:** a Docker account (`sbx login`, once per machine; a personal account was used), Command Line Tools 26.6 for the Homebrew install, and `sbx policy init deny-all` before any sandbox starts.
- **A sandbox sees only its mounted workspace.** Scripts must be fed over stdin (`sbx exec -i`) or put in the workspace. Options go before the sandbox name (`sbx exec -w DIR -e K=V NAME -- cmd`).
- **Own Docker daemon, own kernel** per sandbox; a Postgres container started inside was invisible to the host's Docker.
- **Host access is policy-controlled:** `host.docker.internal` reaches the host only for ports allowed as `localhost:<port>`; other ports return 403.
- **Secrets must exist before the sandbox is created** (the env var holding the placeholder is set at creation). Removing a sandbox removes its scoped secrets.
- **The sandbox auto-stops** when the last session disconnects; the harness should treat an unexpected stop as infrastructure failure.
- **Failure mode:** with the injector down, `claude` hangs rather than erroring; the harness needs its own timeouts.
- **OpenShell v0.1.14 on macOS: not usable** from public artifacts. The official installer needs newer Command Line Tools, and the standalone gateway and the container image both lack the `openshell-driver-docker` binary (open issue #6042); the docs' config keys and binary names did not match the release. Re-check when it matures; the adapter rule (§6) keeps it a later option.

**Spike 2 (before building the loop)** — each item changes the design if it fails:
1. **Repo mount:** `sbx create --clone` (or an equivalent that keeps the host `.git` and untracked files such as `.env` out of the VM). Confirm `git add -A && git diff --cached --binary <base>` works inside and includes new files; the host uses only the patch.
2. **Resume after stop: DONE (passed)** — see item 7b. Host loop reads stdout and stderr separately.
3. **Setting sources: DONE (passed).** `--setting-sources ""` authenticates through the injector and ignores a hostile repo's settings completely; `project,local` and the default fail. See §6. Open: a hostile `.mcp.json` was tested once only.
4. **Dependencies on the pilot repo:** a lockfile that points at private git repositories (Gatehouse's `uv.lock`) does not install in the verifier. Decide per repo class: vendored wheels, a prebuilt dependency volume or template resolved on the host, or a host-side registry proxy. Reconcile `network.registries` (§8) and step 11 (§7) with the preference in §12.
5. **Gate latency on a real suite:** Gatehouse's full integration suite took 4 m 19 s, plus about a minute of install and boot. Define a fast gate for retries and a full gate for the final candidate, and measure both.
6. **Injector hardening: BUILT (S4; real-token call and a real streamed answer still to be run, see `docs/model-injector-contract.md`).** per-run secret as the fake token, loopback only, random port, streaming of long responses, and parallel runs.
7. **Models and budgets: DONE (works, with caveats).** Aliases `sonnet` and `opus` first request a `-5-6` model, get 404, and silently fall back to `-5-5`; explicit IDs `claude-sonnet-5-5` and `claude-haiku-4-5` worked, `claude-opus-4-5` returned 404. **The harness pins explicit model IDs (not aliases) and `harness setup` canary-calls each.** Budget and turn caps stop runs; budget is per-turn (see §10); live stream cost undercounts, so use the final result's cost. Cost is cumulative across `--resume` and the cap is per call (tried 2026-12-30 on the host; the VM-side check is deferred).
7b. **Resume after stop: DONE (passed).** The VM auto-stopped after about 35 s, and the same session resumed with the same session id after auto-stop, explicit `sbx stop`, about 4 minutes idle, and a daemon restart. No keep-alive or state volume is needed (item 2 below).

## 14. Success measures

Recorded per task class, path and model for every run from day one: first-pass rate; retries (median and worst); escalation rate and whether each escalation was justified (one-click label on the report); cost per run; gate passed but the human rejected or reworked the PR; diff size; wall-clock time.

**v1 pilot targets** (3–5 developers, 4 weeks, on Gatehouse plus one TS repo):
- ≥ 70% of PASS / PASS-WITH-FINDINGS branches merged with only minor rework.
- 0 silent failures (each run has a report and a verdict or escalation reason).
- ≥ 80% of escalations labelled justified.
- Median cost on the quick path ≤ $0.50.
- Time to first run ≤ 10 minutes on a fresh machine.
- **Comparison:** the same developers track the same task types done with plain Claude Code (time to merge, rework). The harness must win on rework without losing on time. **Cost is compared only if the pilot has an API key**; on a subscription token cost is estimated from token counts, so it is reported but is not a pass/fail criterion.

**Statistics:** zero failures in *n* clean runs only bounds the failure rate near 3/*n* (30 runs ≈ under 10%). **Across model versions** the record carries over after a 5-run re-check per class, instead of resetting. A failure in the re-check resets that class.

## 15. Evidence status

| Capability | Status |
|---|---|
| Gate blocks "done"; retry cap; restore from base commit; holdouts; policy from base commit | **Tried** (lab, one model, few runs) |
| `--setting-sources user` stops repo settings from disabling our hooks | **Tried** (lab); `--setting-sources ""` also **tried** in the `sbx` spike: ignores hostile repo settings, works through the injector |
| Agent repaired real failures in-session from gate feedback | **Tried** (once) |
| Spec-derived tests caught more planted faults than the repo's own (9/10 vs 4/10) | **Tried once**, one area |
| Weak-but-asserting tests pass structure checks and catch 0/10 faults | **Tried** (hand-written suites) |
| `sbx` microVM with own kernel and own Docker daemon; testcontainers tests in a verifier VM (1,127 integration tests) | **Tried** (Dec 24) |
| `sbx` network policy (deny-all, per-sandbox allows, policy log) | **Tried** |
| Subscription token kept out of the VM through our own host injector | **Tried** (a few short calls) |
| `sbx` built-in secret injection for a subscription token | **Tried, did not work** (v0.57.0) |
| `sbx` API-key injection, registry credentials, custom secrets for private registries | **Untested** (custom-secret test failed) |
| Host-driven loop with `--resume` (separate `exec` calls) | **Tried** (short tasks) |
| Baseline (incl. hidden checks), old tests against new code via `run_subset`, flake re-run, protected paths, patch extraction with staged new files, host-built branch | **Designed** |
| `--setting-sources ""` with injector auth; hostile repo env/apiKeyHelper/hooks/`ANTHROPIC_BASE_URL` ignored | **Tried** (Spike 2) |
| `--resume` after auto-stop, `sbx stop`, 4 min idle, daemon restart | **Tried** (passed) |
| Hostile project `.mcp.json` does not start | **Tried once** (not proven) |
| Injector rejects missing or wrong per-run secret (403), accepts correct one (200) | **Tried** |
| Triage and paths, harness plugin, verifier agent tiers, `init`/`doctor`, run store | **Designed** |
| `--max-budget-usd` / `--max-turns` stop runs; per-turn check; final-result cost accurate, stream events undercount output | **Tried** (caveats §10). Cost vs real bill **unverified** |

## 16. Risks and open questions

- **`sbx` maturity and approval (biggest):** a young tool (v0.57.0), it needs a Docker account, and an org approval is needed. Its license was unclear in the sources I checked. The spike passed the core criteria; the plain Docker + srt fallback and the adapter rule remain. The gate design (§7) doesn't depend on the sandbox.
- **Model credential handling is ours to maintain:** `sbx` cannot inject a subscription token, so we own a small host injector (hardening listed in §12). If `sbx` fixes this, or an API key becomes available, the injector can go.
- **Hidden-check leakage:** hidden checks exist only in gate and baseline VMs, never the writer or review VMs; retry feedback names scenarios only. Verify with a canary check in Spike 2.
- **Subscription limits:** unattended retries and resumes may hit seat usage limits; not tested at volume. Cost is "estimated" under a subscription.
- **Private registries (JFrog and similar):** approach in §12; none of `sbx`'s registry or custom-secret features is tested.
- **OpenShell not yet viable on macOS** (§13); revisit later.
- **Open design points (Spike 2 remaining):** repo mount and the host `.git` (item 1); dependencies for repos with private lockfiles (item 4); gate latency (item 5); injector lifecycle, parallel runs and long streaming (item 6, per-run secret already tried); model-alias fallback (pin IDs).
- **Weak checks still look green:** diff coverage and optional mutation testing narrow the gap but don't close it. Readiness reports say so.
- **Runner hijack beyond the protected list:** the agent's code still runs inside the verifier. Protected paths cover the known hooks; the old-tests-against-new-code check and host-side parsing limit the damage; a human reviews every PR.
- **Triage misroutes:** a large task sent down the quick path will hit its budget and escalate. Track the misroute rate; the user can override.
- **Subscription terms:** fine for a personal pilot; unverified for team or automated use.
- **Spec quality is the real input:** a spec that contradicts the repo is escalated, not solved.
- **Open:** CI verifier location; second reviewer model; who owns the task-class table; how to verify work with no tests (Terraform, migrations, deploys); `sync` noise.

## Glossary

- **Baseline:** the check results on the base commit, cached by base SHA and policy hash.
- **Protected path:** a file restored from base before every gate unless the task opts in; changes are reported.
- **may_change:** a declared list of tests or paths whose behaviour the task is allowed to change.
- **Hidden check:** a check stored outside the repo and visible only to the verifier VM.
- **Finding:** an observation in the report; *blocking* findings escalate, others lead the PR text.
- **Escalation:** a run end with a reason (`cannot-validate`, `limit`, `loop`, `budget`, `infra`, `blocking-finding`, `no-checks`) and a report.
