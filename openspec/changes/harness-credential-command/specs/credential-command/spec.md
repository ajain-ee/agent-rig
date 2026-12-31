## ADDED Requirements

### Requirement: Guided creation of the credential
`harness credential set` SHALL run `claude setup-token` attached to the user's terminal, then read the token with hidden input, validate it as a subscription token, store it in the protected credential file, and print where it was stored and that `harness setup` verifies it. It SHALL NOT read, parse or log the output of `claude setup-token`.

#### Scenario: Successful creation
- **WHEN** the user runs `harness credential set`, approves in the browser, and pastes a valid subscription token at the hidden prompt
- **THEN** the credential file exists with mode `0600`, the command exits 0, and its output names the file and says to run `harness setup`

#### Scenario: Invalid paste
- **WHEN** the pasted value is empty, contains whitespace, starts with `sk-ant-api` or does not start with `sk-ant-oat`
- **THEN** nothing is stored, the command exits 1 with the validation message, and the message does not contain the pasted value

#### Scenario: Login step fails
- **WHEN** `claude setup-token` exits with a non-zero status
- **THEN** the command stops before prompting, stores nothing, and exits 1 with that status in its message

#### Scenario: claude is not installed
- **WHEN** `claude` is not on `PATH`
- **THEN** the command says so, tells the user they can create a token elsewhere and rerun with `--skip-login`, and stores nothing

### Requirement: Non-interactive modes
`harness credential set --from-stdin` SHALL read exactly one line from standard input as the token and SHALL NOT run `claude setup-token` or prompt. `--skip-login` SHALL skip only the `claude setup-token` step. When standard input or output is not a terminal and neither option is given, the command SHALL refuse and name both options.

#### Scenario: From stdin
- **WHEN** a valid token is piped to `harness credential set --from-stdin`
- **THEN** it is validated and stored without any prompt and without running `claude`

#### Scenario: Skip login
- **WHEN** `harness credential set --skip-login` is run in a terminal
- **THEN** `claude setup-token` is not run and the hidden prompt appears

#### Scenario: No terminal
- **WHEN** the command runs with no terminal and no option
- **THEN** it exits 1 explaining that a terminal is needed, naming `--from-stdin` and `--skip-login`

### Requirement: Safe storage
The credential SHALL be stored at `$HARNESS_HOME/credentials/anthropic-oauth` (default `~/.harness/credentials/anthropic-oauth`) in a directory with mode `0700`, written to a temporary file in the same directory created exclusively with mode `0600` and no symlink following, flushed to disk, then renamed over the target. A failed write SHALL leave neither a partial credential nor a temporary file. The token SHALL NOT appear on any command line, in any output or log, or in any exception message.

#### Scenario: Atomic replace
- **WHEN** an existing credential is replaced with `--replace`
- **THEN** at every moment the target path holds either the old complete value or the new complete value

#### Scenario: Failure leaves nothing behind
- **WHEN** writing the temporary file or renaming it fails
- **THEN** the temporary file is removed and the previous credential, if any, is unchanged

#### Scenario: Symlinked directory refused
- **WHEN** the `credentials` directory or the target is a symlink
- **THEN** the command refuses without writing through it

#### Scenario: Token never in process arguments
- **WHEN** the command runs
- **THEN** no subprocess it starts has the token in its arguments

### Requirement: Existing credentials are not silently replaced or shadowed
`set` SHALL refuse when a credential file already exists unless `--replace` is given. `set` SHALL refuse while a keychain item `harness-anthropic-oauth` exists, because the loader prefers the keychain and would ignore the new file, and SHALL name `harness credential remove --keychain` as the fix.

#### Scenario: File exists
- **WHEN** a credential file exists and `--replace` is not given
- **THEN** the command exits 1 and leaves the file unchanged

#### Scenario: Keychain item shadows the file
- **WHEN** a keychain item exists
- **THEN** the command exits 1 before running `claude setup-token`, naming the fix

### Requirement: Status without revealing the credential
`harness credential status` SHALL report which source the loader would use (keychain or file), the file path, whether the file's permissions are safe, whether the value is a valid subscription token, the file's age in days, and whether a keychain item exists that shadows the file. It SHALL NOT print the token or any part of it, SHALL NOT print its length, and SHALL NOT contact the network. It SHALL exit 0 when a usable credential exists and 1 otherwise.

#### Scenario: Usable file credential
- **WHEN** a valid file credential exists and no keychain item does
- **THEN** status reports the file as the source, safe permissions, a valid subscription token and the age, exits 0, and the output does not contain the token

#### Scenario: Nothing stored
- **WHEN** no credential exists
- **THEN** status says so, names `harness credential set`, and exits 1

#### Scenario: Shadowed file
- **WHEN** both a keychain item and a file exist
- **THEN** status says the keychain wins and that the file is ignored

#### Scenario: Unusable file
- **WHEN** the file has group or world permission bits or an invalid value
- **THEN** status reports the problem and the fix without printing the value, and exits 1

### Requirement: Removal
`harness credential remove` SHALL delete the credential file without following symlinks. With `--keychain` it SHALL also delete the keychain item using `security delete-generic-password`, which takes no secret. When nothing exists it SHALL say so and exit 0.

#### Scenario: Remove the file
- **WHEN** a credential file exists and `remove` runs
- **THEN** the file is gone and the command exits 0

#### Scenario: Remove the keychain item
- **WHEN** a keychain item exists and `remove --keychain` runs
- **THEN** `security delete-generic-password -s harness-anthropic-oauth -a <user>` is run and no secret appears in its arguments

#### Scenario: Nothing to remove
- **WHEN** neither exists
- **THEN** the command says there was nothing to remove and exits 0

### Requirement: Missing-credential hints name the command
The loader's missing-credential hint and the `harness setup` `credential` check hint SHALL tell the user to run `harness credential set`, and MAY mention the manual keychain route as an alternative.

#### Scenario: Setup hint
- **WHEN** `harness setup` runs with no stored credential
- **THEN** the `credential` check fails with a hint that starts with `run \`harness credential set\``

#### Scenario: Loader error
- **WHEN** the loader finds no credential
- **THEN** the error's hint includes `harness credential set`
