## MODIFIED Requirements

### Requirement: Evidence comes only from named files and the exec result
The system SHALL build each check's outcome from the adapter's `ExecResult` and the raw bytes of the check's declared report files copied out one file at a time. It SHALL clear every location matching the declared report patterns before the check runs, and SHALL NOT read any other VM output as evidence.

#### Scenario: Report copied out
- **WHEN** a check declares `junit: unit.xml`
- **THEN** only `$HARNESS_OUT/unit.xml` is copied out and passed to `build_outcome` as bytes

#### Scenario: Pattern expansion
- **WHEN** a check declares `junit: ["target/surefire-reports/TEST-*.xml"]`
- **THEN** each matching file under the project root is copied out one at a time and all are merged

#### Scenario: Stale report cleared
- **WHEN** old files match the pattern and the check writes none
- **THEN** the outcome carries no report

#### Scenario: Absent report
- **WHEN** a declared report is not in the VM
- **THEN** the outcome carries no report and the verdict rules decide between a broken check and infra
