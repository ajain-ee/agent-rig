## ADDED Requirements

### Requirement: Run cost is the latest total per conversation
The system SHALL compute the run's spent cost as the sum, over distinct session IDs, of the last `total_cost_usd` reported in each chain of resumed sessions. It SHALL NOT sum the reported totals of sessions that share a session ID. A cost that is missing or not a number SHALL make the spent cost unknown.

#### Scenario: One chain of three sessions
- **WHEN** three sessions with the same session ID report totals 0.04, 0.06 and 0.07
- **THEN** the spent cost is 0.07

#### Scenario: Two chains
- **WHEN** one chain ends at 0.07 and another chain with a different session ID ends at 0.02
- **THEN** the spent cost is 0.09

#### Scenario: Unknown cost
- **WHEN** a session result has no numeric `total_cost_usd`
- **THEN** the spent cost is unknown and the report says "cost unavailable"

### Requirement: Per-session cost is the difference
The system SHALL record, for each session, the reported total, the cost of that session (its total minus the previous total in the same chain, or its own total for the first), and the per-call usage. These figures SHALL be for the report and SHALL NOT drive any decision.

#### Scenario: Second session in a chain
- **WHEN** a chain reports 0.0418 then 0.0444
- **THEN** the second session record holds a total of 0.0444 and a session cost of 0.0026

### Requirement: Each session is capped by the remaining budget
The system SHALL start every writer session with `--max-budget-usd` set to the budget minus the spent cost, and SHALL record the cap in the session record. The system SHALL NOT start a session when the remaining budget is below the minimum session budget.

#### Scenario: Cap on the second session
- **WHEN** the budget is 5.00 and the first session reported a total of 1.20
- **THEN** the second session's command contains `--max-budget-usd 3.8` and the record holds a cap of 3.8

#### Scenario: Too little left
- **WHEN** the remaining budget is below the minimum session budget
- **THEN** no session is started and the run ends `ESCALATE(budget)` with a detail that names the budget and the spent cost

#### Scenario: Spent cost unknown
- **WHEN** the spent cost is unknown
- **THEN** the floor check is skipped and the turn and wall-clock limits still apply

### Requirement: A session that stops on its cap ends the run
The system SHALL classify a session result with subtype `error_max_budget_usd` as a budget stop, and the loop SHALL end the run `ESCALATE(budget)` without retrying. It SHALL NOT report it as an infrastructure error or as a limit.

#### Scenario: Cap reached
- **WHEN** a session returns subtype `error_max_budget_usd` with no result text
- **THEN** the run ends `ESCALATE(budget)`, the session record is kept, and the report states that the cap can be passed by up to one turn

### Requirement: Budget source
The system SHALL take the budget from `--budget`, else from the `standard` path's `budget_usd` in the policy, else from a default of 10.00. A value that is not above the minimum session budget SHALL stop the run before any VM starts.

#### Scenario: Flag wins
- **WHEN** the policy sets `budget_usd: 3` and the command line passes `--budget 2`
- **THEN** the run's budget is 2

#### Scenario: Policy value
- **WHEN** only the policy sets `budget_usd: 3`
- **THEN** the run's budget is 3

#### Scenario: Too small
- **WHEN** the budget is 0.40 and the minimum session budget is 0.50
- **THEN** the run ends with an error before any VM is created

### Requirement: Cost is labelled estimated
The system SHALL label every cost figure in the report "estimated" while the only accepted credential is a subscription token.

#### Scenario: Subscription token
- **WHEN** a run completes with a subscription credential
- **THEN** every cost in `report.md` is followed by "(estimated)"
