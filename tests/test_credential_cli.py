"""Spec: credential-command. No terminal, browser or keychain: every outside effect is a fake."""

import io
import os
import stat

import pytest

from harness import cli
from harness.credential_cli import PASTE_PROMPT, credential_command
from harness.injector.credential import FILE_RELATIVE, KEYCHAIN_SERVICE
from harness.sandbox.base import ProcResult

GOOD = "sk-ant-oat01-" + "A" * 40
OTHER = "sk-ant-oat01-" + "B" * 40


class Security:
    """The `security` CLI with one optional keychain item."""

    def __init__(self, value=None):
        self.value, self.calls = value, []

    def run(self, argv, *, input=None, timeout=None, max_bytes=None):
        self.calls.append(list(argv))
        if argv[1] == "find-generic-password":
            if self.value is None:
                return ProcResult(44, b"", b"not found\n")
            return ProcResult(0, (self.value + "\n").encode() if "-w" in argv else b"attributes\n")
        if argv[1] == "delete-generic-password":
            if self.value is None:
                return ProcResult(44)
            self.value = None
            return ProcResult(0)
        raise AssertionError(argv)


class Harness:
    def __init__(self, tmp_path, keychain=None):
        self.env = {"HARNESS_HOME": str(tmp_path / "home")}
        self.sec = Security(keychain)
        self.login_calls, self.prompts, self.login_rc = [], [], 0
        self.secret, self.tty, self.claude = GOOD, True, "/bin/claude"
        self.out, self.err = io.StringIO(), io.StringIO()
        self.now = lambda: 0.0

    @property
    def path(self):
        return os.path.join(self.env["HARNESS_HOME"], FILE_RELATIVE)

    def run(self, action, stdin="", **kw):
        def login():
            self.login_calls.append(1)
            return self.login_rc

        def read_secret(prompt):
            self.prompts.append(prompt)
            if isinstance(self.secret, BaseException):
                raise self.secret
            return self.secret

        code = credential_command(
            action, out=self.out, err=self.err, stdin=io.StringIO(stdin), env=self.env, runner=self.sec,
            user="me", run_login=login, read_secret=read_secret, is_tty=lambda: self.tty,
            which=lambda name: self.claude, now=self.now, **kw)
        return code

    @property
    def text(self):
        return self.out.getvalue() + self.err.getvalue()

    def stored(self):
        return open(self.path).read() if os.path.exists(self.path) else None


@pytest.fixture
def h(tmp_path):
    return Harness(tmp_path)


def argvs(h):
    return [a for call in h.sec.calls for a in call]


# -- set: the happy path ---------------------------------------------------------------

def test_set_runs_login_prompts_hidden_stores_and_points_to_setup(h):
    assert h.run("set") == 0
    assert h.login_calls == [1] and h.prompts == [PASTE_PROMPT]
    assert h.stored() == GOOD + "\n"
    assert stat.S_IMODE(os.stat(h.path).st_mode) == 0o600
    assert h.path in h.out.getvalue() and "harness setup" in h.out.getvalue()
    assert "scrollback" in h.out.getvalue()
    assert GOOD not in h.text and GOOD not in argvs(h)


@pytest.mark.parametrize("pasted", ["", "   \n", "sk-ant-api03-SECRETSECRET", "hello world 123", "sk-ant-oat01-a b",
                                    "Your token: sk-ant-oat01-" + "Z" * 30])
def test_invalid_paste_stores_nothing_and_is_never_echoed(h, pasted):
    h.secret = pasted
    assert h.run("set") == 1
    assert h.stored() is None
    assert "nothing was stored" in h.err.getvalue() and "paste only the token" in h.err.getvalue()
    for fragment in ("SECRETSECRET", "hello world", "ZZZZ"):
        assert fragment not in h.text


def test_login_failure_stops_before_the_prompt(h):
    h.login_rc = 3
    assert h.run("set") == 1
    assert h.prompts == [] and h.stored() is None and "exit 3" in h.err.getvalue()


def test_claude_missing_names_skip_login(h):
    h.claude = None
    assert h.run("set") == 1
    assert h.login_calls == [] and h.prompts == [] and "--skip-login" in h.err.getvalue()


def test_eof_at_the_prompt_stores_nothing(h):
    h.secret = EOFError()
    assert h.run("set") == 1 and h.stored() is None


# -- set: modes ------------------------------------------------------------------------

def test_from_stdin_reads_one_line_and_runs_nothing(h):
    h.tty = False
    assert h.run("set", stdin=GOOD + "\nignored second line\n", from_stdin=True) == 0
    assert h.login_calls == [] and h.prompts == [] and h.stored() == GOOD + "\n"
    assert "scrollback" not in h.out.getvalue() and GOOD not in h.text


def test_from_stdin_validates_too(h):
    h.tty = False
    assert h.run("set", stdin="sk-ant-api03-nope\n", from_stdin=True) == 1 and h.stored() is None


def test_skip_login_prompts_but_does_not_run_claude(h):
    assert h.run("set", skip_login=True) == 0
    assert h.login_calls == [] and h.prompts == [PASTE_PROMPT] and h.stored() == GOOD + "\n"


def test_no_terminal_and_no_option_is_refused_naming_both_options(h):
    h.tty = False
    assert h.run("set") == 1
    assert "--from-stdin" in h.err.getvalue() and "--skip-login" in h.err.getvalue()
    assert h.login_calls == [] and h.prompts == [] and h.stored() is None


# -- set: existing credentials ---------------------------------------------------------

def test_existing_file_is_kept_without_replace(h):
    assert h.run("set") == 0
    h.secret = OTHER
    h.login_calls.clear()
    assert h.run("set") == 1
    assert h.stored() == GOOD + "\n" and h.login_calls == [] and "--replace" in h.err.getvalue()


def test_replace_swaps_the_credential(h):
    h.run("set")
    h.secret = OTHER
    assert h.run("set", replace=True) == 0
    assert h.stored() == OTHER + "\n"


def test_keychain_item_blocks_set_before_login_and_names_the_fix(tmp_path):
    h = Harness(tmp_path, keychain=GOOD)
    assert h.run("set") == 1
    assert h.login_calls == [] and h.prompts == [] and h.stored() is None
    assert "remove --keychain" in h.err.getvalue()


def test_the_token_is_never_in_any_subprocess_argument(h):
    h.run("set")
    h.run("status")
    h.run("remove", keychain=True)
    assert h.sec.calls, "expected the keychain to have been consulted"
    assert all(call[0] == "security" for call in h.sec.calls)
    assert not any(GOOD in arg or OTHER in arg for arg in argvs(h))
    stored = [c for c in h.sec.calls if c[1] == "add-generic-password"]
    assert stored == []                                  # the harness never writes the keychain


# -- status ----------------------------------------------------------------------------

def test_status_of_a_good_file(h):
    h.run("set")
    h.out.truncate(0), h.out.seek(0)
    h.now = lambda: os.stat(h.path).st_mtime + 3 * 86400
    assert h.run("status") == 0
    text = h.out.getvalue()
    assert "source:       file" in text and "a subscription token" in text and "stored 3 days ago" in text
    assert "owner only" in text and h.path in text
    assert GOOD not in text and str(len(GOOD)) not in text and "sk-ant" not in text


def test_status_with_nothing_stored(h):
    assert h.run("status") == 1
    assert "harness credential set" in h.out.getvalue() and "none" in h.out.getvalue()


def test_status_says_when_the_keychain_shadows_the_file(tmp_path):
    h = Harness(tmp_path)
    h.run("set")
    h.sec.value = OTHER
    h.out.truncate(0), h.out.seek(0)
    assert h.run("status") == 0
    text = h.out.getvalue()
    assert "source:       keychain" in text and "keychain item takes priority" in text
    assert GOOD not in text and OTHER not in text


def test_status_with_loose_permissions_shows_the_problem_and_the_fix(h):
    h.run("set")
    os.chmod(h.path, 0o644)
    h.out.truncate(0), h.out.seek(0)
    assert h.run("status") == 1
    text = h.out.getvalue()
    assert "PROBLEM" in text and "chmod 600" in text and GOOD not in text


def test_status_with_an_invalid_value_is_unusable_and_never_prints_it(h):
    os.makedirs(os.path.dirname(h.path), mode=0o700)
    with open(h.path, "w") as f:
        f.write("sk-ant-api03-SECRETSECRET\n")
    os.chmod(h.path, 0o600)
    assert h.run("status") == 1
    assert "INVALID" in h.out.getvalue() and "SECRETSECRET" not in h.text


# -- remove ----------------------------------------------------------------------------

def test_remove_the_file(h):
    h.run("set")
    h.out.truncate(0), h.out.seek(0)
    assert h.run("remove") == 0
    assert h.stored() is None and "Removed" in h.out.getvalue()


def test_remove_keychain_item_runs_delete_with_no_secret(tmp_path):
    h = Harness(tmp_path, keychain=GOOD)
    assert h.run("remove", keychain=True) == 0
    assert h.sec.value is None
    delete = [c for c in h.sec.calls if c[1] == "delete-generic-password"][0]
    assert delete == ["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", "me"]
    assert GOOD not in h.text


def test_remove_without_the_flag_keeps_the_keychain_item_and_says_so(tmp_path):
    h = Harness(tmp_path, keychain=GOOD)
    assert h.run("remove") == 0
    assert h.sec.value == GOOD and "--keychain" in h.out.getvalue()


def test_remove_with_nothing_says_so_and_succeeds(h):
    assert h.run("remove") == 0 and "Nothing to remove" in h.out.getvalue()


def test_unknown_action_fails(h):
    assert h.run("bogus") == 1


# -- CLI wiring ------------------------------------------------------------------------

def test_cli_parses_the_flags_and_calls_the_command(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "credential_command", lambda action, **kw: seen.append((action, kw)) or 0)
    assert cli.main(["credential", "set", "--replace", "--skip-login"]) == 0
    assert cli.main(["credential", "set", "--from-stdin"]) == 0
    assert cli.main(["credential", "status"]) == 0
    assert cli.main(["credential", "remove", "--keychain"]) == 0
    assert seen[0] == ("set", dict(replace=True, from_stdin=False, skip_login=True, keychain=False))
    assert seen[1][1]["from_stdin"] is True
    assert seen[2][0] == "status" and seen[3][1]["keychain"] is True


def test_cli_requires_an_action():
    with pytest.raises(SystemExit) as exc:
        cli.main(["credential"])
    assert exc.value.code == 2
