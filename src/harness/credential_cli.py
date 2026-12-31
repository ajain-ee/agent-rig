"""``harness credential set | status | remove`` (design D2 to D8).

The token is never printed, never on a command line and never logged. Every
outside effect is a parameter, so tests need no terminal, browser or keychain.
"""

from __future__ import annotations

import getpass
import shutil
import subprocess
import sys
import time
from typing import Callable, Mapping, TextIO

from . import safefs
from .injector import store
from .injector.credential import (KEYCHAIN_SERVICE, CredentialInvalid, CredentialNotFound,
                                  credential_file, load_token, validate)
from .sandbox.base import Runner
from .sandbox.sbx import SubprocessRunner

EXIT_OK = 0
EXIT_FAIL = 1

PASTE_PROMPT = "Paste the token that was printed above (input is hidden): "
PASTE_HINT = "paste only the token itself (one line, starting with `sk-ant-oat`), not the surrounding text"
KEYCHAIN_FIX = "`harness credential remove --keychain`"


def run_claude_login() -> int:
    """``claude setup-token`` attached to this terminal. Its output is never read."""
    try:
        return subprocess.run(["claude", "setup-token"], check=False).returncode
    except OSError:
        return 127


def _default_is_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def credential_command(
    action: str,
    *,
    replace: bool = False,
    from_stdin: bool = False,
    skip_login: bool = False,
    keychain: bool = False,
    out: TextIO | None = None,
    err: TextIO | None = None,
    stdin: TextIO | None = None,
    env: Mapping[str, str] | None = None,
    runner: Runner | None = None,
    user: str | None = None,
    run_login: Callable[[], int] = run_claude_login,
    read_secret: Callable[[str], str] = getpass.getpass,
    is_tty: Callable[[], bool] = _default_is_tty,
    which: Callable[[str], str | None] = shutil.which,
    now: Callable[[], float] = time.time,
) -> int:
    out, err, stdin = out or sys.stdout, err or sys.stderr, stdin or sys.stdin
    runner = runner or SubprocessRunner()
    user = user or getpass.getuser()
    ctx = dict(out=out, err=err, env=env, runner=runner, user=user)
    if action == "set":
        return _set(replace=replace, from_stdin=from_stdin, skip_login=skip_login, stdin=stdin,
                    run_login=run_login, read_secret=read_secret, is_tty=is_tty, which=which, **ctx)
    if action == "status":
        return _status(now=now, **ctx)
    if action == "remove":
        return _remove(keychain=keychain, **ctx)
    print(f"error: unknown credential action {action!r}", file=err)
    return EXIT_FAIL


# -- set ------------------------------------------------------------------------------

def _set(*, replace, from_stdin, skip_login, stdin, run_login, read_secret, is_tty, which,
         out, err, env, runner, user) -> int:
    if store.keychain_item_exists(runner, user):
        print("error: a keychain item already holds a credential, and the harness prefers it over "
              "the file, so a new file would be ignored.", file=err)
        print(f"fix: run {KEYCHAIN_FIX} first, then run `harness credential set` again.", file=err)
        return EXIT_FAIL
    path = credential_file(env)
    if path.exists() or path.is_symlink():
        if not replace:
            print(f"error: a credential already exists at {path}.", file=err)
            print("fix: run `harness credential status`, or `harness credential set --replace` to "
                  "replace it.", file=err)
            return EXIT_FAIL

    if not from_stdin and not is_tty():
        print("error: `harness credential set` needs a terminal (to run `claude setup-token` and to read "
              "the token without echo).", file=err)
        print("fix: run it in a terminal, or use `--from-stdin` (token on one line of standard input) "
              "or `--skip-login` (you already have a token).", file=err)
        return EXIT_FAIL

    if not from_stdin and not skip_login:
        if which("claude") is None:
            print("error: `claude` is not on PATH, so `claude setup-token` cannot run.", file=err)
            print("fix: install Claude Code, or create a token elsewhere and run "
                  "`harness credential set --skip-login`.", file=err)
            return EXIT_FAIL
        print("Running `claude setup-token`. Approve the request in your browser; it will print a token.",
              file=out)
        out.flush()
        code = run_login()
        if code != 0:
            print(f"error: `claude setup-token` failed (exit {code}); nothing was stored.", file=err)
            return EXIT_FAIL

    try:
        value = stdin.readline() if from_stdin else read_secret(PASTE_PROMPT)
    except (EOFError, KeyboardInterrupt):
        print("error: no token was provided; nothing was stored.", file=err)
        return EXIT_FAIL
    try:
        token = validate(value, "input")
    except CredentialInvalid as exc:
        print(f"error: {exc}; nothing was stored.", file=err)
        print(f"fix: {PASTE_HINT}.", file=err)
        return EXIT_FAIL

    try:
        stored = store.store_token(token, env, replace=replace)
    except FileExistsError:
        print(f"error: a credential already exists at {path}.", file=err)
        return EXIT_FAIL
    except (OSError, safefs.UnsafePathError) as exc:
        print(f"error: could not store the credential: {exc}", file=err)
        return EXIT_FAIL
    print(f"Stored the credential in {stored} (readable only by you).", file=out)
    print("Next: run `harness setup` to check it works.", file=out)
    if not from_stdin:
        print("Note: `claude setup-token` printed the token in this terminal; clear your scrollback "
              "if others can see it.", file=out)
    return EXIT_OK


# -- status ---------------------------------------------------------------------------

def _status(*, now, out, err, env, runner, user) -> int:
    fs = store.file_status(env, now=now)
    keychain = store.keychain_item_exists(runner, user)
    usable, source, problem = False, "none", ""
    try:
        _token, source = load_token(runner=runner, env=env, user=user)
        usable = True
    except CredentialNotFound:
        pass
    except CredentialInvalid as exc:
        problem = str(exc)

    print(f"source:       {source if usable else 'none (no usable credential)'}", file=out)
    print(f"keychain:     {'item exists' if keychain else 'no item'} (service {KEYCHAIN_SERVICE})", file=out)
    if not fs.exists:
        print(f"file:         none ({fs.path})", file=out)
    else:
        age = "" if fs.age_days is None else f", stored {fs.age_days:.0f} days ago"
        print(f"file:         {fs.path}{age}", file=out)
        print(f"permissions:  {'ok (owner only)' if fs.safe else 'PROBLEM: ' + fs.problem}", file=out)
        if fs.safe:
            print(f"value:        {'a subscription token' if fs.valid else 'INVALID: ' + fs.problem}", file=out)
    if keychain and fs.exists:
        print("note:         the keychain item takes priority; the file is ignored", file=out)
    if usable:
        return EXIT_OK
    if problem and not fs.exists:
        print(f"problem:      {problem}", file=out)
    if not (keychain or fs.exists):
        print("fix:          run `harness credential set`", file=out)
    elif fs.exists and not (fs.safe and fs.valid) and fs.hint:
        print(f"fix:          {fs.hint}", file=out)
    return EXIT_FAIL


# -- remove ---------------------------------------------------------------------------

def _remove(*, keychain, out, err, env, runner, user) -> int:
    removed_any = False
    try:
        if store.remove_file(env):
            print(f"Removed {credential_file(env)}.", file=out)
            removed_any = True
    except OSError as exc:
        print(f"error: could not remove the credential file: {exc}", file=err)
        return EXIT_FAIL
    if keychain:
        if store.delete_keychain_item(runner, user):
            print(f"Removed the keychain item {KEYCHAIN_SERVICE}.", file=out)
            removed_any = True
    elif store.keychain_item_exists(runner, user):
        print("A keychain item also exists and was kept; use `harness credential remove --keychain` "
              "to remove it too.", file=out)
        removed_any = True   # something exists: not "nothing to remove"
    if not removed_any:
        print("Nothing to remove.", file=out)
    return EXIT_OK
