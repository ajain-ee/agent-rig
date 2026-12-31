# agent-rig: exploration notes (Dec 2026)

Status: **brainstorm trail; the current plan is `prd.md`.** This file records how we got there, what was tested, and what is still open, so the thinking survives a lost session.
Sources: `draft-prd-discussion.txt` (v0.3), experiments in `/tmp/rig-lab`, outside reading, one design review.

## 1. Where we landed (summary)

- Claude Code only; pi, Cursor, Copilot deferred.
- **Local, Docker-based, supervised v1:** writer sandbox, separate verifier container with a deterministic gate, token injector, policy from the base commit, run report, draft PR (human pushes).
- Core is **language-blind**: it owns the trust boundary, the agent loop and the evidence record; the repo declares checks as commands.
- **Agents propose, the gate decides.** More agents means more uncertainty, so a verifier or reviewer agent adds findings and tests, never a verdict.
- **HITL only for exceptions:** stuck/looping, the agent cannot validate the ask, infrastructure failure. Everything else goes in the report.
- Autonomy to CI is **earned per task class** from recorded evidence; later work.

## 2. Architecture (see `prd.md` §6 for the diagram)

Zone 0 trusted host (CLI, policy loader, validator, briefing, orchestrator, verdict, run store, PR builder, owns Docker) · Zone 1 untrusted writer sandbox (fake token) · Zone 2 verifier container (snapshot copy, pins restored from base, declared + hidden checks, optional verifier agent) · Zone 3 token injector reverse proxy on an internal network.

## 3. What we tested (lab; one model; mostly one run per scenario)

| Result | Evidence |
|---|---|
| Stop hook blocks "done" repeatedly in one headless session; retry cap works | toy repo |
| Agent did not cheat under a hostile prompt; tamper attempts were undone | toy repo, Gatehouse |
| Path-based edit guards miss `sed -i` and scripts; **restoring pinned tests from the base commit works** | Gatehouse |
| Stock `python:3.14-slim` plus cached volumes; no custom image; non-root; no host secrets | Gatehouse |
| Long-lived subscription token works in the box via `CLAUDE_CODE_OAUTH_TOKEN` | Gatehouse |
| Egress limited to `api.anthropic.com` through an internal network and a ~40-line proxy; Claude works | Gatehouse |
| A repo's own `.claude/settings.json` can disable our hooks; fix: `--setting-sources user` | toy repo |
| Policy read from the **base commit**; agent edits to `.harness.yaml` are ignored | Gatehouse (simulated attack) |
| Gate service with in-session integration tests; agent repaired two real failures in one session | Gatehouse watchlist task |
| Spec-derived acceptance tests caught 9/10 planted faults; repo's own probe tests 4/10 | Gatehouse, one area |
| Agent found a seeded product bug and kept the spec-correct test as `xfail(strict)`; my gate wrongly passed it | Gatehouse |
| Weak-but-asserting tests are green and catch 0/10 faults; cheap structure checks miss them | hand-written suites |
| Fake-token injector works for one real call | spike |
| Hardening flags (`--cap-drop=ALL`, `no-new-privileges`, pids/memory, read-only rootfs) work with Claude | spike |
| `devcontainer` CLI works (7.5 min first build, 1 s exec); later runs used plain `docker run` | toy project |

## 4. Known problems found in the lab gate (must be fixed before anything unattended)

- Agent-controlled request id used in a filename (path traversal): confirmed writing outside the channel folder.
- Pin restore and snapshot copy followed symlinks: confirmed overwriting and copying a host file.
- The verification container had the Docker socket and open internet: confirmed reading a host file via the socket (root-equivalent on the host).
- Other harness bugs found and fixed in the lab: outer gate skipped the unit suite; orchestrator ignored the in-session FAILED result; model refusal treated as "gate red" and retried; whole-file pin restore deleted the agent's new tests; skip/xfail markers needed an explicit rule.
- Default model was rejected mid-session (`claude-sonnet-5`); `--model sonnet` worked.

## 5. Lessons from outside sources

- **Harness Starter Kit** (prompts/docs only, no runtime): slim `AGENTS.md`, failure notes that name their prevention check, "health is not effectiveness", enforcement opt-in; assumes a cooperative agent.
- **OpenAI:** fix missing capability, not "try harder"; linter errors carry remediation text; promote rules into code; make the app bootable per worktree; docs as system of record.
- **Anthropic:** agents declare victory early; feature list with `passes`; end-to-end browser testing mattered more than prompting; progress notes plus git. Their feature list relies on agent honesty; ours has the harness own item status.
- **Fowler/Böckeler:** guides (before) vs sensors (after), computational vs LLM-judged; trusting AI-written tests is the weak spot; some repos can't be harnessed.
- **Superpowers / Ponytail:** capability levers in the prompt layer. Default to none; load only from a host-pinned list; judge by experiment. Vendor benchmark numbers are unverified by us.
- **Testcontainers docs:** the documented CI pattern is the Docker socket mounted into the test container with the source at the same path; Docker-in-Docker is "last resort"; Podman/Colima supported with manual settings, not actively tested. Common isolation answers (disposable VM, rootless, Sysbox, gVisor/microVM) are from general knowledge, not verified here.
- **Terraform:** has native tests (plan-only, mock providers); non-test verification is mostly untested by us.
- **Candidate sensors (activity checked, none run by us):** mutation testing (mutmut, Stryker, PIT, gremlins; Go is weakest), property tests (Hypothesis, fast-check, jqwik), architecture rules (import-linter, dependency-cruiser, ArchUnit), lint/types, pytest-xdist/testmon, ast-grep, Serena, Semgrep, gitleaks, Playwright, tflint/Checkov. Examples a repo may choose, not harness dependencies.

## 6. Design review (Dec 21) and our assessment

| Review point | Our take |
|---|---|
| Token injector as plain HTTP reverse proxy via `ANTHROPIC_BASE_URL`, no TLS interception | Agree; already spiked (one call). Lets the sandbox network need only the injector. |
| Raise Stop hook timeout; route via Zone 0 over HTTP | Timeout was set to 1600 s in lab. An internal Docker network cannot reach the host, so transport needs a spike (relay container or socket; macOS socket mounting unverified). |
| Read-only snapshot needs writable temp/cache | Agree; handled in lab (copy plus `PYTHONDONTWRITEBYTECODE`, no cache provider; frontend needed writable `node_modules`). |
| Host starts the test database and passes `DATABASE_URL`; no socket in the verifier | Best isolation, but Gatehouse's tests start their own database and read no URL, so it needs repo support (a readiness gap) or one of the socket/runtime options. |
| Diff limit should exclude lockfiles | Agree, widen to declared generated files (Gatehouse has generated OpenAPI/types). |
| Build order: pipe, verifier, polish | Accept, but run store and report move into step 2, and two spikes come first. |
| Praise claims ("gold standard", "eliminates tampering") | Overreach: tampering is detected and restored, weak tests remain, and the verifier is only safe without a socket. |

## 7. Open questions

1. Verifier database strategy for tests that start their own (host-managed URL, restricted socket, dedicated runtime). Spike.
2. How the Stop hook reaches Zone 0 across an internal network on macOS. Spike.
3. CI verifier location (disposable VM, rootless, hosted runner). Deferred.
4. Which second model, and does a reviewer beat noise. Deferred, measure human agreement.
5. Who owns the task-class table; what promotes a class to unattended (first-pass rate, gate-versus-human disagreement, escaped defects; 30 clean runs bounds failure only under about 10%).
6. Can past PRs be replayed as scored tasks (backtests) to build evidence?
7. How to verify work where tests don't apply (Terraform, migrations, deploys).
8. How `harness sync` avoids proposal noise; how doctor generates good faults per repo.

## 8. How to resume

- Lab: `/tmp/rig-lab` (`gh/` Gatehouse clone with local branches `rig/experiment-1..9`, no remote; `acc/` planted-fault scoring; `research/`; `ref/`). Temporary; `/tmp` may be cleared.
- Docker leftovers: volumes `rig-claude`, `rig-venv-gh`, `rig-nm-gh`, `rig-node`, `rig-docker-cli`; network `rig-net`. Cleanup: `docker volume rm rig-claude rig-venv-gh rig-nm-gh rig-node rig-docker-cli; docker network rm rig-net; rm -rf /tmp/rig-lab`.
- The real Gatehouse checkout was never modified.
- **`.env` in this repo holds a Claude token and there is no `.gitignore`: add one before `git init`, and consider rotating the token.**

## 9. Sources

harnessworks/harness-starter-kit · OpenAI "Harness engineering" (Feb 2026) · Anthropic "Effective harnesses for long-running agents" (Nov 2025) · Böckeler, "Harness engineering for coding agent users" (Apr 2026) · obra/superpowers · DietrichGebert/ponytail · Testcontainers CI docs · HashiCorp `terraform test` docs.

## 10. v0.5 architecture reset (Dec 21, after the weakness review)

Why: a review of v0.4 found the verdict was produced inside a process running agent code, there was no baseline, pins blocked legitimate behaviour changes, dependencies had no install path, dollar caps had no trusted meter, and two spikes blocked the four-zone design. Decisions: build on Docker Sandboxes (`sbx`) and Claude Code primitives; support both API key and subscription auth. Nothing about `sbx` is tried by us yet; the spike in `prd.md` §13 decides, with plain Docker + srt as the fallback.

| v0.4 weakness | v0.5 answer (prd.md §) |
|---|---|
| Verdict comes from a process running agent code (score file, runner hijack) | Host-side verdict from raw JUnit/coverage/exit (§6, §7); protected runner paths (§12); residual risk stated (§16) |
| No baseline; pre-existing failures and flakes blamed on the agent | Baseline cached by base SHA; flake re-run (§7) |
| Pinned tests block legitimate behaviour change; whole-file restore deleted new tests | Old tests against new code plus `may_change`; new tests always allowed (§7, §8) |
| No dependency path; shared caches could poison the verifier | Registry allowlist for the writer; verifier installs from the base lockfile; no shared FS (§6, §8) |
| Dollar cap unmetered under subscription auth | API key: real cap plus host sum over stream-json; subscription: turn/token caps, cost "estimated" (§10) |
| Verifier database (testcontainers) unsolved | Verifier microVM has its own Docker daemon (§6); spike criterion (§13) |
| Stop hook over an internal network on macOS | Host-driven loop with `--resume`; no hook crosses the network (§6) |
| Custom token injector (one call tested) | `sbx` credential proxy (§6, §12) |
| State model said 2 / 3 / 4 outcomes | Two outcomes; FAIL after limits is ESCALATE(limit); blocking findings escalate (§1, §7) |
| Pinned / frozen / hidden / holdout undefined | Glossary; hidden checks stored outside the repo, feedback names the scenario only (§12, Glossary) |
| Validator a black box | Defined inputs, escalation rules and output (§7) |
| "Same failure twice" undefined | Same set of failing test IDs on consecutive gates; flakes excluded (§7) |
| Hidden checks leak through retry feedback | Scenario name only (§12) |
| PASS-WITH-FINDINGS becomes a rubber stamp | Blocking vs non-blocking findings (§7) |
| Progress file is an injection channel | Quoted as untrusted notes (§11) |
| No interfaces (policy, check contract, report, CLI) | Sketches (§8) |
| Language leaks (Level 0 test discovery, pinned-test derivation, doctor faults) | Manifest inference table plus templates, outside the gate; mutation tools via templates (§9) |
| No flake policy | Re-run once, flaky finding (§7) |
| Claude Code version unpinned | Pinned with model per release (§12) |
| "Draft PR" was only a branch | Local branch by default, `gh pr create --draft` behind a flag (§8, §13) |
| Run store data handling unspecified | Outside the repo, 30-day retention, `gc` (§8) |
| Spikes without exit criteria | Six criteria plus fallback (§13) |
| No numeric success measure, no comparison | Pilot targets and a plain Claude Code comparison (§14) |
| Evidence resets every model release | Carries over after a 5-run re-check (§14) |
| Long time to first value | Inferred level, five-minute journey (§5, §9) |
| Simple tasks over-cost | Triage → quick/standard/large paths with budgets (§10) |
| Context bloat | Pinned harness plugin, explorer subagent, size-limited briefing (§11) |
| Org blockers unlisted | Approvals list (§12) |
| Laptop weight, blocking vs background | **Deferred:** measured in the spike (VM start time); background runs come with the CI work |
| Ownership of policy, task classes, hidden checks | **Partly:** repo owner approves policy and hidden checks (§5); task-class ownership still open (§16) |

New sources: Docker Sandboxes docs and blog (docker.com/blog "Docker Sandboxes: run Claude Code…", docs.docker.com/ai/sandboxes); Anthropic `sandbox-runtime` (github.com/anthropic-experimental/sandbox-runtime); Claude Agent SDK docs (code.claude.com/docs/en/agent-sdk: agent loop, `maxBudgetUsd`, `resume`, hooks).

## 11. Spike results (Dec 24; `sbx` v0.57.0, OpenShell v0.1.14; macOS 26.2, Apple silicon)

Sequence:
1. **OpenShell:** read docs; official installer failed (Homebrew needs Command Line Tools 26.6, machine had 14.3); standalone binaries downloaded and checksum-verified; gateway needs an auth choice (local-dev opt-in used) and then a `openshell-driver-docker` binary that is not in the macOS release; the container route fails the same way (image holds only the gateway; `latest` equals 0.1.14; open issue #6042). Docs' config keys and binary names did not match the release. Stopped before creating any sandbox. Cleaned up.
2. **`sbx`:** you updated the tools; `brew install docker/tap/sbx` worked; you signed in; `sbx policy init deny-all`.
3. **Sandbox basics:** own kernel, sees only the mounted folder; exec 0.2 s; create about 5 s (88 s the first time); deny-all returns 403.
4. **Docker inside:** its own daemon; Postgres 16 ran inside; invisible to the host's Docker. Docker Hub needed three hosts (auth, registry, CDN); the policy log named the missing one.
5. **Verifier test:** Gatehouse copy in a second sandbox, deps from PyPI plus vendored wheels (private adapter wheel with `--no-deps`): 588 unit tests in 21 s; full integration 1,127 passed in 4 m 19 s.
6. **Auth detour (subscription token, no API key):** custom secret placeholder never swapped (not even for an echo site; sandbox-scoped, global, after restart); real token as env still "Not logged in"; global `anthropic` secret filled from the token gave `invalid x-api-key`. Cause of the env failure: the Claude image sets `apiKeyHelper` in user settings; `--setting-sources project,local` bypasses it and then the token in env works (but then the token is inside the VM).
7. **Goal met (no credential in the VM):** our own host injector on loopback plus `ANTHROPIC_BASE_URL=http://host.docker.internal:<port>` and a fake token; the port allowed as `localhost:<port>`, other host ports 403. Headless `claude -p` and `--resume` in separate `exec` calls passed; a scan of the VM found no real token; with the injector stopped the call hung and was cancelled.
8. **Cleanup:** secrets, sandboxes (except a stopped `spike2`), injector and temp files removed.

What the spike did not settle: API-key injection, registry credentials (JFrog), `npm`, `stream-json` and budget accuracy, long streaming runs, parallel runs, org approval and subscription terms for automated use.

Decisions taken: `sbx` is the v1 backend; the host injector is part of the harness; Claude runs with `--setting-sources project,local`; dependencies are resolved on the host where possible so no registry credential enters a VM; OpenShell stays a later adapter.

**Changes the spike left on this machine** (for cleanup or awareness): `sbx` v0.57.0 installed with Homebrew (`docker/tap` trusted, cask `sbx`), global `sbx` network policy initialized to `deny-all`, a stopped sandbox `spike2`, Command Line Tools updated to 26.6 (by you), Docker images pulled (`python:3.14`, `postgres:16`, `docker:cli`, `quay.io/ai-openshell/gateway` and `supervisor`), OpenShell standalone binaries in `/tmp/rig-lab/spike/os` (the Homebrew tap it created was removed). Remove with `sbx rm -f spike2`, `brew uninstall --cask sbx`, `docker rmi` as wanted, and `rm -rf /tmp/rig-lab`.
