## MODIFIED Requirements

### Requirement: New escalation reason
The system SHALL treat `bad-policy` and `host-not-approved` as escalation reasons alongside the PRD §7 reasons. `bad-policy` means the policy file cannot be read or fails validation; `host-not-approved` means a host the policy needs is not approved by the host catalog, which the repository author cannot fix.

#### Scenario: Reason recorded
- **WHEN** a run ends `ESCALATE(bad-policy)`
- **THEN** `run.ended` and `report.md` both name the reason `bad-policy`

#### Scenario: Host reason recorded
- **WHEN** a run ends `ESCALATE(host-not-approved)`
- **THEN** `run.ended` and `report.md` both name the reason `host-not-approved`, and the report is not labelled `bad-policy`
