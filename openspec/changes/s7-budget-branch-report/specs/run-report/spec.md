## ADDED Requirements

### Requirement: Report layout
The system SHALL write `report.md` for every run, including escalations, with these sections in order: the verdict line, findings (or the escalation reason and detail), gates, cost and time, branch, task, the agent's message, network, and policy and checks. Everything the S1 report stub recorded SHALL still be present.

#### Scenario: PASS-WITH-FINDINGS
- **WHEN** a run ends `PASS-WITH-FINDINGS`
- **THEN** the findings section comes before the gates section and lists each finding with its check and subjects

#### Scenario: Escalation
- **WHEN** a run ends `ESCALATE(loop)`
- **THEN** the findings section states the reason and the loop's detail, the branch section says none was built, and the last patch file is named

#### Scenario: Apply by hand
- **WHEN** a run ends in any escalation and at least one patch was stored
- **THEN** the report prints the path of the last patch and a `git apply` command for it, and says it is unverified

#### Scenario: Stub contents kept
- **WHEN** any run ends
- **THEN** the report still shows the task, the base commit, the policy source and hash, and the checks

### Requirement: Cost and time section
The report SHALL show the spent cost, the budget, one line per session (total, session cost, cap), the wall-clock time and the label "estimated", and SHALL say when overshoot beyond the cap is possible.

#### Scenario: Three sessions
- **WHEN** a run used three sessions in one chain
- **THEN** the report shows three lines and a total equal to the last session's total

### Requirement: Untrusted text is quoted
The system SHALL place the task and the agent's final message inside a code fence longer than the longest backtick run they contain, SHALL place shorter text that quotes repository or agent content (finding messages, subjects, history lines, hosts) inside a single-line code span that cannot be closed from inside, SHALL truncate the agent's message to 2,000 characters, and SHALL NOT put such text in a heading, a link target or a commit message.

#### Scenario: Message tries to close the fence
- **WHEN** the agent's message contains a line of five backticks and a markdown heading
- **THEN** the fence is at least six backticks and the heading is rendered inside the quote

#### Scenario: Long message
- **WHEN** the message is 5,000 characters
- **THEN** the report holds the first 2,000 and says it was truncated

### Requirement: Network section
The report SHALL list the policy log entries (host, allowed or blocked, rule, count) of the writer VM, saved before that VM is destroyed (the verifier VMs' logs are not stored), with a note that blocked `:443 forward` entries and `<host>.<vm>.docker.internal` aliases are normal. When the policy log cannot be read the section SHALL say it is unavailable and the run SHALL NOT fail for that reason.

#### Scenario: Registry allowed then blocked
- **WHEN** the log shows a registry allowed during install and blocked afterwards
- **THEN** both entries appear with their counts

#### Scenario: Log unavailable
- **WHEN** reading the policy log fails
- **THEN** the section says "unavailable" and the verdict is unchanged

### Requirement: Restored paths and findings are visible
The report SHALL list every protected path the gate restored and every finding, including non-blocking ones, in the verdict's own section.

#### Scenario: Restored path
- **WHEN** the gate restored `Makefile`
- **THEN** the report lists `Makefile` as restored from base
