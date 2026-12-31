## ADDED Requirements

### Requirement: Credential sources and order
The system SHALL load the real subscription token from the macOS keychain (generic password, service `harness-anthropic-oauth`) first and from a protected file (`$HARNESS_HOME/credentials/anthropic-oauth`, default `~/.harness/credentials/anthropic-oauth`) second. It SHALL NOT read the token from the repository, a `.env` file, or any environment variable.

#### Scenario: Keychain wins
- **WHEN** both a keychain item and a file exist
- **THEN** the keychain value is used

#### Scenario: File fallback
- **WHEN** the keychain has no item and the file exists with safe permissions
- **THEN** the file's value is used

#### Scenario: Environment ignored
- **WHEN** `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` is set in the host environment and no keychain item or file exists
- **THEN** loading fails as "not found" and the environment values are not used

### Requirement: Protected file rules
The credential file SHALL be a regular file (not a symlink), owned by the current user, with no group or world permission bits. Otherwise it SHALL be refused with a message that includes the `chmod 600` fix.

#### Scenario: Loose permissions
- **WHEN** the file is readable by group or others
- **THEN** loading fails and the message names the file and the fix, without printing its content

#### Scenario: Symlink refused
- **WHEN** the credential path is a symlink
- **THEN** loading fails without following it

### Requirement: Only a subscription token is accepted
The loaded value SHALL be stripped of surrounding whitespace and SHALL start with `sk-ant-oat`. Any other value, including an API key (`sk-ant-api…`), SHALL be refused with a message that only a subscription token from `claude setup-token` is supported.

#### Scenario: API key refused
- **WHEN** the stored value starts with `sk-ant-api`
- **THEN** loading fails with the "only a subscription token is supported" message

#### Scenario: Empty value
- **WHEN** the stored value is empty or only whitespace
- **THEN** loading fails as "empty credential"

#### Scenario: Valid token
- **WHEN** the stored value starts with `sk-ant-oat`
- **THEN** loading succeeds and returns a token object whose `repr` and `str` are redacted

### Requirement: Missing credential gives a storage hint
When no source has a credential, the error SHALL tell the user how to create and store one: run `claude setup-token`, then `security add-generic-password -s harness-anthropic-oauth -a "$USER" -w` (with the token prompted, never passed as an argument).

#### Scenario: Nothing stored
- **WHEN** neither the keychain nor the file has a credential
- **THEN** the error includes both storage options and does not suggest putting the token on a command line
