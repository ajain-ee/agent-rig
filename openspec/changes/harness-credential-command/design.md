## Context

S4's loader reads the real token from the macOS keychain, then from `$HARNESS_HOME/credentials/anthropic-oauth` (regular file, yours, `0600`, no symlink), and accepts only a value starting `sk-ant-oat`. Nothing creates that file or item. Creating a subscription token is itself interactive: `claude setup-token` ("Set up a long-lived authentication token", requires a subscription) opens a browser approval and prints the token.

The host has a Claude Code login in its keychain already, but reusing it was considered and rejected (see D1).

**Facts from this machine** (2026-12-30): `claude` 2.1.308 on the host; `claude setup-token` takes no options; the Claude Code login item `Claude Code-credentials` exists in the keychain (existence only was checked; its contents were not read). The expiry, refresh rotation and scope of that login token are **not verified**; the reasoning against reusing it rests on how such tokens normally behave.

## Goals / Non-Goals

**Goals:**
- One command to get a working credential: `harness credential set`.
- The token is never on a command line, in a log, on screen, or in a world-readable file, and a half-written file is never left behind.
- Failures name the exact fix, including the shadowing trap.

**Non-Goals:**
- Reusing or refreshing Claude Code's own login.
- Automatic capture from `claude setup-token`'s output (pseudo-terminal scraping).
- Writing the keychain.
- Token expiry tracking or renewal; API keys.

## Decisions

### D1. Create a dedicated long-lived token; do not borrow Claude Code's login (*Decided*)
`setup-token` yields a token meant for non-interactive use, independent of the user's own session. Borrowing the login item would mean: access tokens that expire quickly, refresh-token rotation that can log the user out of Claude Code (two programs writing one item), a broader scope than inference, and a cross-app keychain prompt. A separate token has none of those costs. The price is one browser approval, once.

### D2. The harness runs `claude setup-token`, the user pastes the result, hidden (*Proposed*)
```
harness credential set
  1. refuse if a keychain item exists (it would shadow the file)       -> exit 1 with the fix
  2. refuse if a file exists unless --replace
  3. run `claude setup-token` with the terminal's stdin/stdout/stderr  -> user approves in the browser
  4. prompt (hidden): "Paste the token that was printed above"
  5. validate (credential.validate: subscription token, no whitespace)
  6. store atomically (D3)
  7. print where it was stored and "run `harness setup` to verify"
```
The harness does not read the child's output, so nothing about the printed token is parsed or logged. `--from-stdin` skips steps 3 and the prompt and reads one line from stdin (for scripts and tests); `--skip-login` skips step 3 only (for someone who already has a token). Step 3 is skipped with a clear message when `claude` is not on `PATH` (the user can create the token elsewhere and paste it).

*Alternative:* capture the token by running `setup-token` under a pseudo-terminal and parsing its output. Rejected for now: the CLI draws a terminal UI, its output format is not a contract, and a parsing miss would either fail confusingly or capture the wrong text. Revisit if the paste step proves annoying.

### D3. File storage only, atomic and safe (*Decided*)
The keychain would be nicer, but `security add-generic-password -w <token>` puts the token on a command line (visible in `ps`), and the prompting form needs a TTY under our control. We control a file write completely, so the harness writes the file and keeps keychain support for reading only.

`store_token(token, env)`:
- create `credentials/` with mode `0700` (via `safefs`, which refuses symlinks);
- write to a temp file in the same directory with `O_CREAT|O_EXCL|O_NOFOLLOW`, mode `0600`, `fsync`;
- `os.replace` onto `anthropic-oauth` (atomic; on failure remove the temp file);
- the content is the token plus a newline.

A failed write never leaves a partial credential and never leaves the temp file readable by others.

### D4. The keychain shadowing trap is an error, not a warning (*Decided*)
The loader prefers the keychain. A user with an old keychain item who runs `set` would store a new file that is silently ignored. So `set` refuses while a keychain item exists, naming `harness credential remove --keychain` (or the `security delete-generic-password -s harness-anthropic-oauth` command). `status` reports both sources and which one wins.

### D5. `status` never reveals the value (*Decided*)
It prints: the winning source, the file path, whether permissions are safe, whether the value passes validation (reported as "subscription token" or the validation error), and the file's age (mtime, in days). It does not print length, prefix or any substring of the token. It does not call the network.

### D6. `remove` is explicit about what it removes (*Proposed*)
`remove` deletes the file (refusing symlinks). `--keychain` also deletes the keychain item with `security delete-generic-password -s harness-anthropic-oauth -a <user>` (no secret involved). With neither present it says so and exits 0.

### D7. Hints point at the command (*Decided*)
The loader's missing-credential hint and the `harness setup` credential check say `run \`harness credential set\``. The manual `security add-generic-password` route stays documented as an alternative.

### D8. Testable without a terminal (*Proposed*)
The command takes its seams as arguments: `run_claude_login` (a callable that runs `claude setup-token` and returns its exit code), `read_secret` (the hidden prompt), `runner` (for `security`), `env`, and an output stream. Unit tests drive all branches with fakes. One manual check covers the real `claude setup-token` and the real hidden prompt.

## What was exercised for real (2026-12-30)

`claude setup-token` was run under a pseudo-terminal by a throwaway script (not by `harness credential set` itself, which cannot read its output by design), the user approved in the browser, and the printed token was handed to `credential_command("set", from_stdin=True)`. Observed: the CLI opens a browser (and prints the sign-in URL if it cannot), accepts an optional pasted code, then prints "Long-lived authentication token created successfully! Your OAuth token (valid for 1 year)". The token was stored `0600` in `~/.harness/credentials/anthropic-oauth`, `harness credential status` reported a valid subscription token, and `harness setup` passed `credential` and `model-canary`. This also shows capturing the token under a pseudo-terminal works when the window is wide (so the token does not wrap), which D2 rejected as fragile; it remains a possible later improvement.

**Not exercised:** the in-command login step with inherited stdio, and the hidden `getpass` prompt in a real terminal (task 4.1).

## Risks / Trade-offs

- **The paste step is manual** → accepted; it is the part that cannot be automated safely. The harness does everything around it and validates the result.
- **`claude setup-token` may need a TTY or behave differently in a non-interactive shell** → run only when `sys.stdin.isatty()` and `sys.stdout.isatty()`; otherwise tell the user to use `--from-stdin` or `--skip-login`.
- **The pasted text may contain the whole screen output, not only the token** → validation rejects whitespace and wrong prefixes with a clear message that never echoes the input; the hint says to paste only the token line.
- **Terminal echo or scrollback** → the prompt uses `getpass` (no echo). The token printed by `claude setup-token` itself is outside our control and will remain in the terminal scrollback; the command's closing message says so and suggests clearing it.
- **Token lifetime is unknown to the harness** → `status` shows the file's age only. A rejected token is caught by the canary in `harness setup`, which already says to rerun `harness credential set`.
- **Another process of the same user can read the file** → the same exposure the keychain read already had; the file is `0600` in a `0700` directory.

## Open Questions

0. The CLI states the token is valid for 1 year, so `status` could warn near expiry; the age is already shown. Not added yet.
1. Should `set` offer to run the model canary at the end (`--verify`)? Proposed: no, print the next step; `harness setup` already does it and costs a few tokens.
2. Should `status` warn when the file is older than some age? Proposed: not until the real lifetime of a `setup-token` token is known; show the age.
