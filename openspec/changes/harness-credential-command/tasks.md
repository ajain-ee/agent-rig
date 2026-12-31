## 1. Storage

- [x] 1.1 Create `src/harness/injector/store.py`: `store_token(token, env, *, replace)` with a `0700` directory (via `safefs`, no symlinks), an exclusive `0600` temp file, `fsync`, atomic `os.replace`, and cleanup of the temp file on any failure
- [x] 1.2 Add `remove_file(env)` (no symlink following; returns whether something was removed) and `file_status(env)` (exists, safe permissions, age in days, validation result) without ever returning the value
- [x] 1.3 Add `keychain_item_exists(runner, user)` (`security find-generic-password` without `-w`) and `delete_keychain_item(runner, user)` (`security delete-generic-password -s harness-anthropic-oauth -a <user>`)
- [x] 1.4 Tests: modes `0700`/`0600`, atomic replace (old or new, never partial), failure injection at write and at rename leaves no temp file and keeps the old value, symlinked directory and target refused, no token in any subprocess argv, status never contains the value

## 2. The `harness credential` commands

- [x] 2.1 Add the `credential` subparser to `cli.py` with `set` (`--replace`, `--from-stdin`, `--skip-login`), `status`, and `remove` (`--keychain`); wrap in `terminate_as_exception()`
- [x] 2.2 Implement `set`: keychain-shadow refusal, existing-file refusal, terminal check, `claude setup-token` with inherited stdio (fail on non-zero, helpful message when `claude` is missing), hidden prompt via `getpass`, validation with `credential.validate`, store, closing message (path, `harness setup`, scrollback note)
- [x] 2.3 Implement `--from-stdin` (one line, no prompt, no `claude`) and `--skip-login`
- [x] 2.4 Implement `status` (source, path, permissions, validity, age, shadowing; exit 0 only for a usable credential) and `remove` (file, `--keychain`, nothing-to-remove)
- [x] 2.5 Inject the seams (`run_claude_login`, `read_secret`, `runner`, `env`, `is_tty`, output stream) so tests need no terminal
- [x] 2.6 Tests for every scenario in the spec, including: invalid pastes never echoed, login failure stores nothing, claude missing, no terminal, `--from-stdin` does not run `claude`, shadow and exists refusals, output never contains the token

## 3. Hints and docs

- [x] 3.1 Change `STORE_HINT` in `credential.py` and the `harness setup` credential hint to lead with `harness credential set` (keep the manual route as an alternative); update the existing tests that assert the old wording
- [x] 3.2 Update `docs/model-injector-contract.md` (credential section) and the PRD first-run journey to use `harness credential set`
- [x] 3.3 Run the full test suite; confirm `git status` shows no credential file or token in the repo

## 4. Manual check (needs a terminal and a subscription)

- [ ] 4.1 Run `harness credential set` for real (real `claude setup-token`, real hidden prompt), then `harness credential status` and `harness setup`; record the outcome in `design.md`, including how the file's age and the scrollback note read in practice
