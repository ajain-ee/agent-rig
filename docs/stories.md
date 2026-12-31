# agent-rig v1 MVP stories

Source: `docs/prd.md` v0.8 (§7, §13). Assumes a Python core with `uv` (not yet confirmed). Each story becomes one OpenSpec change.

Suggested order: S2, S1, S3, S5, S4, S6, S7 (S5 before S4: the gate needs no model, so the whole verification half works before any agent runs).
End-to-end acceptance test, on a small public repo: a good task ends `PASS`; a seeded task that cannot pass ends `ESCALATE(loop)`; each writes a report.

## S1. Project skeleton, policy loader and run store
**As a developer, I can start a run and get a durable record of it.**
- `harness run "<task>"` generates a host-side run ID, records the base SHA, and creates `~/.harness/runs/<id>/`.
- Policy loads from `git show <base>:.harness.yaml`, ignoring working-tree edits.
- With no policy file, checks are inferred from manifests (fixed table) and labelled INFERRED. With nothing inferable, the run ends `ESCALATE(no-checks)`.
- Every run writes `run.jsonl` and `report.md`, including escalations.
- Run IDs are host-generated, and host file operations refuse symlinks.

## S2. Verdict engine (pure code, no VMs)
**As a reviewer, I can trust the verdict because it is computed on the host from raw files.**
- Parses exit codes, JUnit XML and coverage XML.
- Applies the §7 rules in order: missing or unparseable report gives `ESCALATE(infra)`; flake re-run pass; new failures versus baseline; old-tests-against-new-code (only with `run_subset`); disappeared or skipped tests; secrets and low diff coverage as findings.
- Exit-code-only degradation for checks with no report, with the "per-test comparison unavailable" finding.
- Fixture-based tests cover every rule and the rule order.

## S3. Sandbox adapter and `harness setup`
**As a developer, I get a working microVM backend and a clear check of my machine.**
- Five core operations over `sbx`: create, exec, copy in, copy out of a named file, destroy. Plus the extras it needs: `state`, `policy_log`, `list_names`, `destroy_prefix`, and per-VM network rules at create. stdout and stderr are read separately.
- Every check runs under an in-VM `timeout`. `run_state` comes from facts (the host's own clock and the kernel boot id read before and after each exec), never from exit codes, which are ambiguous (`exit 125`, `137`, `143` collide with `sbx` and `timeout`).
- Files come out one named file at a time and are verified on the host (regular file, size cap, no symlinks). A hostile VM cannot leak a host file.
- VMs are named `harness-<run id>-<role>`, logged before creation, destroyed on error and on interrupt, and findable after a crash.
- The adapter declares its capabilities. A missing capability gives `ESCALATE(infra)`.
- `harness setup` checks the `sbx` install and version, login, daemon, `deny-all` policy, runs a create/exec/destroy smoke test, and warns about leftover VMs. The credential check and the model canary move to S4.
- An unexpected sandbox stop is treated as an infrastructure failure.

## S4. Model injector
**As a security owner, the real token never enters a VM.**
- Loopback only, random port opened for one sandbox, per-run secret that doubles as the writer's fake token. Missing or wrong secret gets 403.
- Forwards only `POST /v1/messages` (and `count_tokens`) to `api.anthropic.com`, swapping the value of the `Authorization: Bearer` header; reads the token from the OS keychain or a protected file. **Subscription token only** (API keys are refused).
- The orchestrator owns its lifecycle (in-process, one per run): start before the writer, stop after. The injector gives S6 facts (a start-up probe from inside the VM, and request, denied and error counts with the time since the last request); S6 decides when a silent writer means `ESCALATE(infra)` (Claude hangs instead of erroring).
- Writer VMs use the `claude` image (`create(..., agent="claude")`); the `shell` image has no `claude`.
- Includes a test that scans a VM for the real token.
- Adds the credential check and the canary call of each pinned model ID to `harness setup` (S3 built the check registry), run through the injector so it proves the path the writer will use.
- Contract for S6: `docs/model-injector-contract.md`.

## S5. Baseline and gate
**As a developer, checks run in a fresh verifier VM and are compared to the base commit.**
- Baseline runs once per `(base SHA, policy hash, hidden-checks hash, tool versions)`, cached in `baseline.json`.
- The gate creates a fresh VM from a clean base checkout with the validated patch applied and protected paths restored, runs `install` in a network window (registries only, then revoke and restart, then verified closed), runs checks with the network closed and copies out `$HARNESS_OUT`. `install` is any command, so it can also `docker pull`. Python and `uv` only; templates as a dependency cache are deferred.
- Patch extraction stages untracked files (`git add -A && git diff --cached --binary`). The host rejects symlinks, submodule changes, paths outside the repo and unopted exec bits, restores protected paths (including `vendor/`), and runs gitleaks when installed.
- The VM is destroyed after each gate.

## S6. Writer session and the host-driven loop
**As a developer, the agent works until the gate is green, or the run escalates.**
- Briefing builder: task, acceptance statement, `AGENTS.md`, and the repo's `CLAUDE.md` quoted in (not read under `--setting-sources ""`).
- Writer runs `claude -p` with `--setting-sources ""`, explicit model IDs, `--plugin-dir`, and `--resume` between gates.
- On red, resume with a short teaching message. The same failing set gives `ESCALATE(loop)`.
- `ESCALATE(limit)` on retry, turn, wall-clock and diff-size limits.
- Agent-session errors are hard stops, not "gate red". A refusal comes back as an ordinary success with no change, so it ends `ESCALATE(no-change)` after one nudge.
- The writer VM has no host mount: the host builds the base tree plus a one-commit `.git`, the install window runs as in the gate, and the patch is extracted against that recorded commit.
- Contract for S7: `docs/writer-loop-contract.md`. S6 ends a green run `gated`; the final verdict and the branch are S7.

## S7. Budget meter, branch builder and final report
**As a reviewer, I get a branch that is exactly what was gated, with evidence.**
- The run's cost is the latest `total_cost_usd` per conversation (it is **cumulative** across `--resume`, tried 2026-12-30), summed across conversations. Each session gets `--max-budget-usd` = budget minus spent (the cap is **per call**, checked per turn, so it can overshoot by one turn). Breach, or too little left to start a session, gives `ESCALATE(budget)`. There is no live meter (`exec` is batch). Cost is *estimated* while only a subscription token is accepted.
- The host builds `harness/<slug>` by applying the last verified patch onto the base commit, never using the VM's `.git`.
- Final verdict: `PASS` (only minor findings: lockfile or build-config change, opted-in protected path, missing secret scanner), `PASS-WITH-FINDINGS` (anything else) or `ESCALATE(reason)`. Every finding is listed. An escalation gets no branch; the report names the last patch and the `git apply` command.
- `report.md` leads with findings, then gates, cost (exact or "estimated"), time and restored paths; the policy log feeds the network section.
- The writer VM is destroyed at the end (already done by S6's context manager); the report's network section uses the writer VM's policy log, saved just before it is destroyed. Contract: `docs/verdict-and-branch-contract.md`.

## S8. `harness doctor`: what is missing before a run
**As a developer, I am told what is missing on this machine and in this repo, and how to fix it.**
- Layers, cheapest first: machine (the cheap checks of `setup`), repo (static, from the base commit), and with `--baseline` the real baseline in a VM, with no model tokens.
- Every warning or failure has a fix line; the last line is the next step; exit 1 when anything fails.
- Also fixes the inferred uv install, which had no registries and failed the baseline with a 403.
- Contract: `docs/doctor-and-init-contract.md`.

## S9. `harness init`: propose the repo's files
**As a developer, I get a reviewed-by-me `.harness.yaml` and `AGENTS.md` skeleton for my repo.**
- Proposes only what it can prove (Python with `uv.lock` and pytest in the lock), validated by the real policy parser, printed by default.
- `--write` creates the files, never overwrites, never runs git; it prints the commit commands.
- Moves a repo from Inferred to Declared: per-test evidence, so a bare `PASS` is possible.

## Deferred (after MVP)
Triage and paths, the validator, hidden checks, harness plugin skills, `--pr`, grading the checks (`doctor --grade`: mutation or spot-checks), the large path.
