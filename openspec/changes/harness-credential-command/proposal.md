## Why

S4 needs a model credential on the host, but today the user must create and store it by hand: run `claude setup-token`, copy the token, then run `security add-generic-password ...` correctly (prompted, never as an argument). That is the clumsiest step of first-run setup, and it is easy to get wrong in ways that fail later and obscurely (loose file permissions, an API key instead of a subscription token, a stale keychain item shadowing a new file). The harness should manage the credential's lifecycle itself.

## What Changes

- Add `harness credential set | status | remove`.
- `set` runs `claude setup-token` attached to the user's terminal (the user approves once in the browser), then asks for the token with **hidden input** (or reads one line from stdin with `--from-stdin`), validates it (subscription token only), and stores it in the protected file `$HARNESS_HOME/credentials/anthropic-oauth` (mode `0600`, directory `0700`) with an atomic replace. The token is never printed, never put on a command line, and never logged.
- `status` reports where the credential would come from (keychain or file), that it has the right shape, the file's permissions and age, and any shadowing, without printing any part of the value.
- `remove` deletes the stored file and, with `--keychain`, the keychain item (`security delete-generic-password`, which takes no secret).
- Refuse to store a file credential while a keychain item exists (it would be shadowed, since the keychain wins), with the exact fix.
- Point the existing missing-credential hints (the loader error and the `harness setup` credential check) at `harness credential set`.
- Not in this change: reusing Claude Code's own login from its keychain item (short-lived tokens, refresh rotation could log the user out, wider scope), capturing the token from `claude setup-token`'s output through a pseudo-terminal (fragile), writing to the keychain (`security add-generic-password -w` needs the token on its command line or a TTY), refreshing or expiring tokens, API keys.

**Depends on** `s4-model-injector` (the credential loader and the file location). The two small hint edits in S4's `model-credential` and `harness-setup` requirements are written here as part of the new capability, so this change validates before S4 is archived; fold them into those specs when archiving.

**Assumptions to confirm** (reasoned in `design.md`):
1. A hidden paste is acceptable for the one step the harness cannot automate safely.
2. File storage only; the keychain remains a read source for people who set it up by hand.
3. `claude setup-token` needs a real terminal and the host `claude` binary; `--from-stdin` is the non-interactive path.

## Capabilities

### New Capabilities
- `credential-command`: the `harness credential` subcommands: guided creation, status, removal, safe storage, shadow handling, and the hint wording that sends users to them.

### Modified Capabilities
<!-- none at spec level yet: the hint changes to model-credential and harness-setup are captured as requirements of credential-command until S4 is archived -->

## Impact

- New code: `src/harness/injector/store.py` (atomic protected-file write, removal, status) and `src/harness/credential_cli.py` or a section of `cli.py` (subcommands, prompt, running `claude setup-token`); parser entries in `cli.py`; hint text in `credential.py`.
- No change to the injector, the proxy or the adapter.
- `run.jsonl` is not involved (these commands are outside a run).
- Docs to update: `docs/model-injector-contract.md` (credential section), PRD §1 first-run journey.
