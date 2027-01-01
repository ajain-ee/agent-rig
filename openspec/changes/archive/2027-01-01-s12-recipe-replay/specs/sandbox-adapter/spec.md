## ADDED Requirements

### Requirement: Image identity
The adapter SHALL provide the sandbox image identity of a VM (from `sbx inspect --format json`), or report that it is unknown when the sandbox cannot say. The value SHALL be an opaque string the harness compares for equality and stores.

#### Scenario: Identity available
- **WHEN** the adapter is asked for a running VM's identity
- **THEN** it returns the string the sandbox reports for the VM's image

#### Scenario: Two VMs from one image
- **WHEN** two VMs are created from the same image
- **THEN** both report the same identity

#### Scenario: Not reported
- **WHEN** the sandbox does not expose an identity
- **THEN** the adapter reports unknown and does not raise
