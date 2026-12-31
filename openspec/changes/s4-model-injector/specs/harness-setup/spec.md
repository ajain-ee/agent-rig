## ADDED Requirements

### Requirement: Credential check
`harness setup` SHALL include a `credential` check that loads the model credential through the credential loader and reports pass with the source (keychain or file) when it succeeds. It SHALL fail with the storage hint when the credential is missing, with the `chmod` hint when the file is too open, and with the "only a subscription token is supported" message for another type. It SHALL NOT print the token or any part of it beyond stating that it is a subscription token.

#### Scenario: Credential present
- **WHEN** a valid subscription token is in the keychain
- **THEN** the check passes and says it came from the keychain

#### Scenario: Credential missing
- **WHEN** no credential is stored
- **THEN** the check fails with the storage hint and the exit code is 1

#### Scenario: Output never contains the token
- **WHEN** the check runs with a valid token
- **THEN** the printed output does not contain the token

### Requirement: Model canary through the injector
`harness setup` SHALL include a `model-canary` check that requires the `sbx`, daemon, virtualization, login, deny-all and credential checks. It SHALL start an injector, create a `claude`-agent VM named `harness-setup-<id>` with the injector's network rule, run the injector's probe, and for each pinned model ID run `claude -p` with `--model <id>`, `--max-turns 1`, `--output-format json` and `--setting-sources ""` through the injector from inside the VM. It SHALL pass only if every model's result is not an error, and SHALL always destroy the VM and stop the injector.

#### Scenario: All models answer
- **WHEN** the credential is valid and every pinned model is available
- **THEN** the check passes and lists each model

#### Scenario: Cleanup on failure
- **WHEN** a model call fails or times out
- **THEN** the VM is destroyed, the injector is stopped, and no `harness-setup-*` VM remains

#### Scenario: Skipped when a prerequisite fails
- **WHEN** the `credential` or `deny-all` check fails
- **THEN** the canary is skipped, not run

### Requirement: Canary failures are classified
The canary SHALL report which model failed and classify the cause: `injector unreachable` (probe failure or no request seen), `rejected by Anthropic` (an authentication or permission error), `model not found` (a 404 for the model), or `timeout` (a request seen but no answer in time), using the injector's activity signal and the call's JSON result.

#### Scenario: Unknown model
- **WHEN** a pinned model ID returns a not-found error
- **THEN** the check fails naming that model and "model not found"

#### Scenario: Bad token
- **WHEN** Anthropic rejects the token
- **THEN** the check fails with "rejected by Anthropic" and a hint to run `claude setup-token` again

### Requirement: Claude Code version warning
The canary SHALL read `claude --version` inside the VM and SHALL warn, not fail, when it differs from the tested version, and SHALL include the version in its message.

#### Scenario: Different version
- **WHEN** the VM's `claude` reports a version other than the tested one
- **THEN** the check still passes if the models answered, with a warning that the version is untested

### Requirement: Pinned models
The model IDs the canary calls SHALL come from one constant in the harness (`claude-sonnet-5-5` and `claude-haiku-4-5`), not from the repository's policy and not from aliases.

#### Scenario: Aliases are not used
- **WHEN** the canary builds its calls
- **THEN** every `--model` value is an explicit ID from the constant
