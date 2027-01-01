# host-queue Specification

## Purpose
TBD - created by archiving change s13a-host-catalog. Update Purpose after archive.
## Requirements
### Requirement: A denial is recorded for the policy owner
When a host is denied, the system SHALL append one record per denied host to `hosts/pending.jsonl` under the store root, and SHALL log a `hosts.denied` event in the run log. Each record SHALL be one JSON line with `host`, `run_id`, `recipe_digest`, `reason` and `ts`. `reason` SHALL be `not-in-catalog`, `no-catalog` or `catalog-invalid`. The file SHALL be created with mode 0600 and SHALL NOT be written through a symlink.

#### Scenario: Two hosts denied
- **WHEN** a run is denied for `a.example` and `b.example`
- **THEN** the file gains two lines, one per host, each with the run id and the recipe digest, and the run log has a `hosts.denied` event

#### Scenario: Reason for a missing catalog
- **WHEN** a run is denied because no catalog exists
- **THEN** each record has `reason: no-catalog`

#### Scenario: Reason for an invalid catalog
- **WHEN** a run is denied because the catalog fails validation
- **THEN** each record has `reason: catalog-invalid`

#### Scenario: Approved hosts are not recorded
- **WHEN** a run lists `pypi.org` (approved) and `evil.example` (not)
- **THEN** only `evil.example` is recorded

#### Scenario: Symlink refused
- **WHEN** `hosts/pending.jsonl` is a symlink
- **THEN** nothing is written through it, and the run still ends `ESCALATE(host-not-approved)`

### Requirement: Recording never hides or changes the denial
The system SHALL end the run `ESCALATE(host-not-approved)` whether or not the record could be written. When the write fails, the system SHALL add a note to the run's detail saying the queue was not updated and why.

#### Scenario: Queue not writable
- **WHEN** the queue file cannot be written
- **THEN** the run still ends `ESCALATE(host-not-approved)` naming the hosts, and the detail notes that the queue was not updated

### Requirement: Concurrent runs record safely
The system SHALL write each record with a single append, so that concurrent runs do not interleave or lose lines and no lock is needed.

#### Scenario: Two runs at once
- **WHEN** two runs are denied at the same moment
- **THEN** the file holds both records as whole lines

### Requirement: `harness hosts pending` lists what is waiting
`harness hosts pending` SHALL read the queue and print one row per host with the number of denials, the first and last time it was seen and the most recent run id, most recently seen first. It SHALL skip a line that is not a valid record, SHALL say how many it skipped, and SHALL print every value with control characters removed. It SHALL exit 0, including when the queue is empty or missing, and SHALL NOT change any file.

#### Scenario: Aggregated rows
- **WHEN** the queue has three lines for `a.example` and one for `b.example`
- **THEN** the output has two rows, `a.example` with count 3 and `b.example` with count 1

#### Scenario: Most recent first
- **WHEN** `b.example` was seen after `a.example`
- **THEN** `b.example` is listed first

#### Scenario: Empty queue
- **WHEN** the queue file does not exist
- **THEN** the output says nothing is waiting and the exit code is 0

#### Scenario: Damaged line
- **WHEN** one line is not valid JSON
- **THEN** the other rows are printed and the output says one line was skipped

#### Scenario: Terminal escapes in a record
- **WHEN** a record's `host` contains an escape sequence
- **THEN** the printed row has the control characters removed

#### Scenario: Read only
- **WHEN** the command runs
- **THEN** the queue file, the catalog and the sandbox policy are unchanged

### Requirement: The queue never approves a host
The system SHALL NOT read the queue when it decides whether a host is approved, and no command SHALL copy a queued host into the catalog.

#### Scenario: Queued host stays denied
- **WHEN** `evil.example` is in the queue and the catalog does not list it
- **THEN** the next run that needs it is denied again

#### Scenario: Denied hosts are not learned
- **WHEN** a host has been denied ten times
- **THEN** it is not approved by that fact

