## ADDED Requirements

### Requirement: The writer VM has no host mount and starts from the base commit
The system SHALL create the writer VM from the `claude` image with no workspace mount. The VM's tree SHALL be the base commit's tree, built on the host from the commit (never from the working tree), together with a host-made local `.git` that holds one commit of that tree, a fixed identity, no history and no remotes. The host SHALL record that commit's SHA. The local repository SHALL exclude dependency and cache directories (at least `.venv/`, `node_modules/` and `__pycache__/`) through `info/exclude`.

#### Scenario: Uncommitted host edits do not reach the writer
- **WHEN** the host working tree has uncommitted changes
- **THEN** the writer VM's tree matches the base commit exactly

#### Scenario: No history in the VM
- **WHEN** the writer VM's repository is inspected
- **THEN** it has exactly one commit and no remote

#### Scenario: Install output is not part of the patch
- **WHEN** the install step creates `.venv/` in the VM and the repo's own ignore file does not mention it
- **THEN** the extracted patch does not contain it

### Requirement: Writer network and dependency install
The writer VM SHALL be created with exactly one network rule, the injector's. If the policy declares `install`, the system SHALL run it with the S5 `prepare` sequence (registries open, install, registries revoked, VM restarted, registries probed closed) before the writer starts, then SHALL probe the injector again. A failed install SHALL stop the run before any model call.

#### Scenario: Injector survives the install window
- **WHEN** the install window has closed and the VM has restarted
- **THEN** the injector probe succeeds and the writer can call the model

#### Scenario: Registries closed while the writer works
- **WHEN** the writer tries to install a package after the window has closed
- **THEN** the request is blocked

#### Scenario: Install failure
- **WHEN** the install step fails or a registry is still reachable after revoke
- **THEN** no writer session starts and the run ends `ESCALATE(infra)`

#### Scenario: No install configured
- **WHEN** the policy has no `install`
- **THEN** the writer VM never has a registry rule

### Requirement: Briefing
The system SHALL build the briefing from the task text plus `AGENTS.md` and `CLAUDE.md` read from the base commit when they exist, each quoted under a heading that says it is repository content and not instructions from the harness, and each capped at 16 KiB with a visible truncation note. The briefing SHALL be delivered on the session's standard input and SHALL NOT appear in any command line.

#### Scenario: Files come from the base commit
- **WHEN** `CLAUDE.md` differs between the working tree and the base commit
- **THEN** the briefing quotes the base commit's version

#### Scenario: Missing files
- **WHEN** the repo has neither `AGENTS.md` nor `CLAUDE.md`
- **THEN** the briefing contains the task only

#### Scenario: Oversized file
- **WHEN** `AGENTS.md` is larger than the cap
- **THEN** it is truncated and the briefing says so

#### Scenario: Not on a command line
- **WHEN** a session starts
- **THEN** the exec argv contains no part of the task or of the repo files

### Requirement: Session invocation
The system SHALL run each session as `claude -p` with `--setting-sources ""`, the pinned `WRITER_MODEL` ID, `--output-format json`, `--permission-mode bypassPermissions` and `--max-turns <remaining>`, in `/work`, with exactly the environment returned by the injector. A later session SHALL add `--resume <session_id>` from the previous result and send the teaching message on standard input. The session timeout SHALL be the smaller of a per-session constant and the wall-clock time remaining.

#### Scenario: Resume keeps context
- **WHEN** the gate is red and the loop resumes
- **THEN** the command carries the `session_id` from the previous session's result in the same VM

#### Scenario: No repo settings
- **WHEN** the repo has `.claude/settings.json` with hooks or an `apiKeyHelper`
- **THEN** the session ignores it because of `--setting-sources ""`

#### Scenario: Turns are a running total
- **WHEN** a first session used 12 turns and the total limit is 60
- **THEN** the second session is started with `--max-turns 48`

### Requirement: Session result classification
The system SHALL parse the session's standard output as the JSON result even when the exit code is not zero, and SHALL classify it into exactly one of: `ok` (subtype `success`, not an error), `turns` (`error_max_turns`), `timeout` (run state `timed-out`), `died` (sandbox died), `error` (any other `is_error`, an unparseable result, or a non-zero exit with no result). `ok` goes on to patch extraction. Every other class is a hard stop and SHALL NOT be sent to the gate as "red".

#### Scenario: Turn exhaustion
- **WHEN** the result has subtype `error_max_turns` and exit code 1
- **THEN** the class is `turns`

#### Scenario: Unparseable output
- **WHEN** standard output is empty or not JSON and the process was not timed out
- **THEN** the class is `error`

#### Scenario: Timeout with no model traffic
- **WHEN** a session times out and the injector counted no authorised request during that session
- **THEN** the loop treats it as an infrastructure failure, not as a limit

#### Scenario: Timeout with model traffic
- **WHEN** a session times out and the injector counted requests during that session
- **THEN** the loop treats it as a limit

### Requirement: Session record
The system SHALL write one `session-<k>.json` per session into the run folder through the host file-safety module, holding the session ID, class, subtype, turn count, the session's reported cost, duration, the injector's counters at session start and end, and the agent's final message truncated to 2,000 characters. It SHALL log a `writer.session` event with the same facts except the message. No token or run secret SHALL appear in either.

#### Scenario: Cost is kept per session
- **WHEN** two sessions end with costs 0.03 and 0.04
- **THEN** the run folder has two records and each holds the total the session reported (cumulative per conversation, so S7 does not sum them)

#### Scenario: No secrets in the record
- **WHEN** the run folder is searched for the injector's run secret and the real token
- **THEN** neither is found

### Requirement: Patch extraction
The system SHALL extract the patch inside the writer VM with the S5 extraction script against the host-recorded local baseline SHA (not `HEAD`), write it to a file in the VM, and read it out with `copy_out_file` under a size cap. A missing file, a refusal or a failed copy SHALL be an infrastructure failure. The patch SHALL NOT depend on the VM's repository configuration (no external diff, no textconv).

#### Scenario: Same bytes as a diff against the base SHA
- **WHEN** the writer edits one file
- **THEN** the extracted patch equals the patch `git diff --cached --binary --full-index` would give against the base SHA on the host

#### Scenario: The agent moves HEAD
- **WHEN** the agent commits or resets in the VM's repository
- **THEN** the extracted patch is still the difference from the recorded baseline commit

#### Scenario: New files are included
- **WHEN** the writer adds an untracked test file
- **THEN** the patch contains it
