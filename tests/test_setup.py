"""Spec: harness-setup. Uses pinned real `sbx` output from tests/fixtures/sbx/."""

import copy
import io
import json
from pathlib import Path

import pytest

from fakesbx import Behave, FakeSbx
from harness.injector import Activity, InjectorUnreachable
from harness.injector.credential import (CredentialInvalid, CredentialNotFound, Token, STORE_HINT)
from harness.models import PINNED_MODELS
from harness.sandbox.setup import (REGISTRY, CheckResult, SetupCheck, SetupContext, Status,
                                   exit_code, render, run_checks, setup_command)

FIX = Path(__file__).parent / "fixtures" / "sbx"


def load(name):
    return json.loads((FIX / name).read_text())


REAL = "sk-ant-oat01-REALREALREALREAL"
FAKE_SECRET = "sk-ant-oat01-RUNSECRET"


class StubInjector:
    """What the canary needs from an injector, without a socket. Records its own lifecycle."""

    network_rule = "localhost:4242"

    def __init__(self, fake: FakeSbx, *, probe_error: Exception | None = None):
        self.fake, self.probe_error = fake, probe_error
        self.requests = 0
        self.stopped_with_vms: list[str] | None = None
        self.probed = False

    def hit(self) -> None:
        self.requests += 1

    def probe(self, adapter, handle, **kw):
        self.probed = True
        if self.probe_error:
            raise self.probe_error

    def writer_env(self):
        return {"ANTHROPIC_BASE_URL": "http://host.docker.internal:4242", "CLAUDE_CODE_OAUTH_TOKEN": FAKE_SECRET}

    def activity(self):
        return Activity(self.requests, 0, 0, None)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stopped_with_vms = [n for n in self.fake.vms if n.startswith("harness-setup-")]
        return False


def claude_script(stub: StubInjector, *, version="2.1.358 (Claude Code)", reply=None):
    """The VM's `claude`: every model call reaches the injector (``stub.hit``) and answers ``reply``."""
    ok = json.dumps({"type": "result", "is_error": False, "result": "OK"}).encode()

    def handler(command):
        if "--version" in command:
            return Behave(out=(version + "\n").encode())
        out = reply(command) if reply else ok
        return Behave(rc=0 if b'"is_error": false' in out or b'"is_error":false' in out else 1,
                      out=out, effect=lambda vm: stub.hit())
    return handler


def healthy() -> tuple[FakeSbx, SetupContext]:
    fake = FakeSbx()
    fake.diagnose_doc = load("diagnose_ok.json")
    fake.policy_doc = load("policy_ls.json")
    stub = StubInjector(fake)
    fake.claude = claude_script(stub)
    ctx = SetupContext(runner=fake, which=lambda name: "/usr/local/bin/sbx",
                       token_loader=lambda: (Token(REAL), "keychain"),
                       injector_factory=lambda token: stub)
    ctx.stub = stub  # type: ignore[attr-defined]
    return fake, ctx


def by_name(results):
    return {c.name: r for c, r in results}


def set_check(fake, check_id, **changes):
    for c in fake.diagnose_doc["checks"]:
        if c["id"] == check_id:
            c.update(changes)
            return
    raise KeyError(check_id)


def test_fixtures_have_the_ids_setup_depends_on():
    ids = {c["id"] for c in load("diagnose_ok.json")["checks"]}
    assert {"daemon", "virtualization", "authentication", "global-network-policy"} <= ids
    rules = load("policy_ls.json")["rules"]
    assert any(r["id"] == "default-deny-all" and r["decision"] == "deny" for r in rules)
    names = [r["name"] for r in load("ls.json")]
    assert all(isinstance(n, str) for n in names)


def test_all_checks_pass():
    fake, ctx = healthy()
    results = run_checks(ctx)
    assert {r.status for _, r in results} == {Status.PASS}
    assert exit_code(results) == 0
    assert not fake.vms                      # the smoke test removed its VM


def test_sbx_not_installed_fails_and_skips_the_rest():
    fake, ctx = healthy()
    ctx.which = lambda name: None
    r = by_name(run_checks(ctx))
    assert r["sbx"].status is Status.FAIL and "brew" in r["sbx"].hint
    assert all(r[n].status is Status.SKIP for n in r if n not in ("sbx", "gitleaks", "credential"))
    assert exit_code(run_checks(ctx)) == 1
    assert not fake.calls                    # nothing was run


@pytest.mark.parametrize("version", [b"sbx version v0.60.1 abc\n", b"sbx version v0.50.0 abc\n"])
def test_a_different_version_warns_but_does_not_fail(version):
    fake, ctx = healthy()
    fake.version_out = version
    r = by_name(run_checks(ctx))
    assert r["sbx"].status is Status.WARN and "untested" in r["sbx"].message
    assert exit_code(run_checks(ctx)) == 0


def test_unreadable_version_warns():
    fake, ctx = healthy()
    fake.version_out = b"???\n"
    assert by_name(run_checks(ctx))["sbx"].status is Status.WARN


def test_not_logged_in_fails_with_the_login_hint_and_skips_the_smoke_test():
    fake, ctx = healthy()
    set_check(fake, "authentication", status="fail", message="not authenticated")
    results = run_checks(ctx)
    r = by_name(results)
    assert r["login"].status is Status.FAIL and "sbx login" in r["login"].hint
    assert r["smoke-test"].status is Status.SKIP and "login" in r["smoke-test"].message
    assert not fake.vms and not fake.commands("create")
    assert exit_code(results) == 1


def test_daemon_down_fails_and_uses_the_tools_own_hint():
    fake, ctx = healthy()
    set_check(fake, "daemon", status="fail", message="not running", hint="start it with X")
    r = by_name(run_checks(ctx))
    assert r["daemon"].status is Status.FAIL and r["daemon"].hint == "start it with X"
    assert r["deny-all"].status is Status.SKIP and r["leftover-vms"].status is Status.SKIP


def test_diagnose_unreadable_fails_cleanly():
    fake, ctx = healthy()
    fake.diagnose_doc = None
    r = by_name(run_checks(ctx))
    assert r["daemon"].status is Status.FAIL and "diagnose" in r["daemon"].message


def test_a_missing_diagnose_id_is_a_failure_not_a_pass():
    fake, ctx = healthy()
    fake.diagnose_doc["checks"] = [c for c in fake.diagnose_doc["checks"] if c["id"] != "authentication"]
    assert by_name(run_checks(ctx))["login"].status is Status.FAIL


def test_policy_not_initialised_fails_with_the_hint():
    fake, ctx = healthy()
    set_check(fake, "global-network-policy", status="fail", message="not initialised")
    r = by_name(run_checks(ctx))
    assert r["deny-all"].status is Status.FAIL and "sbx policy init deny-all" in r["deny-all"].hint
    assert r["smoke-test"].status is Status.SKIP


def test_policy_that_is_not_deny_all_fails():
    fake, ctx = healthy()
    fake.policy_doc = {"rules": [r for r in load("policy_ls.json")["rules"] if r["id"] != "default-deny-all"]}
    r = by_name(run_checks(ctx))
    assert r["deny-all"].status is Status.FAIL and "not deny-all" in r["deny-all"].message


def test_smoke_test_cleans_up_when_it_fails():
    fake, ctx = healthy()
    fake.then(Behave(rc=0, effect=lambda vm: setattr(vm, "boot_id", "00000000-0000-0000-0000-000000000000")))
    r = by_name(run_checks(ctx))
    assert r["smoke-test"].status is Status.FAIL and "sandbox-died" in r["smoke-test"].message
    assert not [n for n in fake.vms if n.startswith("harness-setup-")]


def test_smoke_test_failure_on_create_leaves_nothing():
    fake, ctx = healthy()
    fake.create_rc = 1
    r = by_name(run_checks(ctx))
    assert r["smoke-test"].status is Status.FAIL
    assert not fake.vms


def test_orphan_vm_warns_with_a_removal_command():
    fake, ctx = healthy()
    fake.add_vm("harness-20260101T000000Z-deadbeef-writer")
    results = run_checks(ctx)
    r = by_name(results)["leftover-vms"]
    assert r.status is Status.WARN
    assert "harness-20260101T000000Z-deadbeef-writer" in r.message
    assert "`sbx rm --force harness-2026" in r.hint
    assert exit_code(results) == 0           # a warning does not fail setup


def test_a_registered_check_runs_alongside_the_others():
    fake, ctx = healthy()
    extra = SetupCheck("example", lambda c: CheckResult(Status.PASS, "all good"), ("sbx",))
    results = run_checks(ctx, [*REGISTRY, extra])
    assert by_name(results)["example"].message == "all good"
    assert [c.name for c, _ in results][-1] == "example"


def test_a_failing_added_check_fails_setup_and_skips_dependents():
    fake, ctx = healthy()
    bad = SetupCheck("example", lambda c: CheckResult(Status.FAIL, "broken", "run X"))
    dep = SetupCheck("dependent", lambda c: CheckResult(Status.PASS, "ok"), ("example",))
    results = run_checks(ctx, [*REGISTRY, bad, dep])
    assert by_name(results)["dependent"].status is Status.SKIP and exit_code(results) == 1


def test_output_lists_each_check_with_status_and_hint():
    fake, ctx = healthy()
    set_check(fake, "authentication", status="fail", message="not authenticated")
    out = io.StringIO()
    code = setup_command(out, ctx)
    text = out.getvalue()
    assert code == 1
    assert "FAIL" in text and "fix: run `sbx login`" in text and "SKIP" in text
    assert text.rstrip().endswith("failed, 0 warnings") or "failed" in text.splitlines()[-1]


def test_cli_setup_subcommand_is_wired(monkeypatch, capsys):
    from harness import cli
    monkeypatch.setattr(cli, "setup_command", lambda out: 0)
    assert cli.main(["setup"]) == 0


def test_gitleaks_check_warns_when_missing_and_passes_when_present():
    from harness.sandbox.setup import SetupContext, Status, check_gitleaks
    missing = check_gitleaks(SetupContext(which=lambda name: None))
    assert missing.status is Status.WARN and "brew install gitleaks" in missing.hint
    assert check_gitleaks(SetupContext(which=lambda name: "/usr/bin/gitleaks")).status is Status.PASS


# -- credential check and model canary (S4) ------------------------------------------------

def failing_loader(exc):
    def load_token():
        raise exc
    return load_token


def model_calls(fake):
    """Each in-VM `claude -p` call as the argv after `--`, minus the timeout wrapper."""
    out = []
    for call in fake.calls:
        if "--" in call and call[1] == "exec":
            inner = call[call.index("--") + 1:][4:]
            if inner[:2] == ["claude", "-p"]:
                out.append(inner)
    return out


def exec_env(fake):
    for call in fake.calls:
        if call[1] == "exec" and "-e" in call:
            return dict(a.split("=", 1) for i, a in enumerate(call) if i and call[i - 1] == "-e")
    return {}


def error_reply(message):
    return lambda command: json.dumps({"type": "result", "is_error": True, "result": message}).encode()


def test_missing_credential_hint_leads_with_the_command():
    fake, ctx = healthy()
    ctx.token_loader = failing_loader(CredentialNotFound("no model credential found", STORE_HINT))
    r = by_name(run_checks(ctx))["credential"]
    assert r.hint.startswith("run `harness credential set`")


def test_credential_check_passes_and_names_the_source_not_the_value():
    fake, ctx = healthy()
    r = by_name(run_checks(ctx))["credential"]
    assert r.status is Status.PASS and "keychain" in r.message and REAL not in r.message
    ctx.token_loader = lambda: (Token(REAL), "file")
    assert "protected file" in by_name(run_checks(ctx))["credential"].message


@pytest.mark.parametrize("exc,expect_in_hint,expect_in_message", [
    (CredentialNotFound("no model credential found", STORE_HINT), "security add-generic-password", "no model credential"),
    (CredentialInvalid("/x is readable by other users", "`chmod 600 /x`"), "chmod 600", "readable by other users"),
    (CredentialInvalid("the credential in the keychain is an API key; only a subscription token is supported",
                       "create one with `claude setup-token`"), "claude setup-token", "only a subscription token"),
])
def test_credential_check_failures_carry_the_fix(exc, expect_in_hint, expect_in_message):
    fake, ctx = healthy()
    ctx.token_loader = failing_loader(exc)
    results = run_checks(ctx)
    r = by_name(results)["credential"]
    assert r.status is Status.FAIL and expect_in_hint in r.hint and expect_in_message in r.message
    assert exit_code(results) == 1


def test_canary_passes_through_a_claude_vm_with_the_injectors_rule():
    fake, ctx = healthy()
    results = run_checks(ctx)
    r = by_name(results)["model-canary"]
    assert r.status is Status.PASS, r
    assert all(m in r.message for m in PINNED_MODELS) and "2.1.358" in r.message
    created = [c for c in fake.calls if c[1] == "create" and "harness-setup-" in c[3]]
    assert [c[-1] for c in created] == ["shell", "claude"]            # smoke test first, then the canary VM
    assert any(c[1:3] == ["policy", "allow"] and c[-1] == "localhost:4242" for c in fake.calls)
    assert ctx.stub.probed


def test_canary_calls_each_pinned_model_with_the_documented_flags_and_the_fake_token():
    fake, ctx = healthy()
    run_checks(ctx)
    calls = model_calls(fake)
    assert [c[c.index("--model") + 1] for c in calls] == list(PINNED_MODELS)
    for call in calls:
        assert call[:2] == ["claude", "-p"]
        assert call[call.index("--max-turns") + 1] == "1"
        assert call[call.index("--output-format") + 1] == "json"
        assert call[call.index("--setting-sources") + 1] == ""
    env = exec_env(fake)
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == FAKE_SECRET and REAL not in repr(fake.calls)
    assert env["ANTHROPIC_BASE_URL"].startswith("http://host.docker.internal:")


def test_canary_never_uses_aliases():
    fake, ctx = healthy()
    run_checks(ctx)
    models = {c[c.index("--model") + 1] for c in model_calls(fake)}
    assert models == set(PINNED_MODELS) and not models & {"sonnet", "opus", "haiku"}


def test_canary_leaves_nothing_behind_and_destroys_the_vm_before_the_injector_stops():
    fake, ctx = healthy()
    run_checks(ctx)
    assert not [n for n in fake.vms if n.startswith("harness-setup-")]
    assert ctx.stub.stopped_with_vms == []


def test_unknown_model_is_reported_by_name():
    fake, ctx = healthy()
    fake.claude = claude_script(ctx.stub, reply=lambda command: error_reply(
        'API Error: 404 {"type":"not_found_error","message":"model: claude-haiku-4-5"}')(command)
        if "claude-haiku-4-5" in command else claude_ok_bytes())
    r = by_name(run_checks(ctx))["model-canary"]
    assert r.status is Status.FAIL and "claude-haiku-4-5: model not found" in r.message
    assert "claude-sonnet-5-5: " not in r.message


def claude_ok_bytes():
    return json.dumps({"type": "result", "is_error": False, "result": "OK"}).encode()


def test_rejected_token_is_classified_with_a_hint_to_recreate_it():
    fake, ctx = healthy()
    fake.claude = claude_script(ctx.stub, reply=error_reply("Failed to authenticate. API Error: 401 invalid bearer token"))
    results = run_checks(ctx)
    r = by_name(results)["model-canary"]
    assert r.status is Status.FAIL and "rejected by Anthropic" in r.message and "claude setup-token" in r.hint
    assert exit_code(results) == 1


def test_error_without_any_request_seen_means_the_injector_was_unreachable():
    fake, ctx = healthy()

    def no_traffic(command):
        if "--version" in command:
            return Behave(out=b"2.1.358 (Claude Code)\n")
        return Behave(rc=1, out=error_reply("Failed to authenticate. API Error: 401")(command))   # no stub.hit()

    fake.claude = no_traffic
    r = by_name(run_checks(ctx))["model-canary"]
    assert r.status is Status.FAIL and "injector unreachable" in r.message
    assert len(model_calls(fake)) == 1                                  # stopped after the first


def test_timeout_after_traffic_is_a_timeout_and_without_traffic_is_unreachable():
    fake, ctx = healthy()

    def slow(command):
        if "--version" in command:
            return Behave(out=b"2.1.358 (Claude Code)\n")
        ctx.stub.hit()
        return Behave(hang=True)

    fake.claude = slow
    r = by_name(run_checks(ctx))["model-canary"]
    assert r.status is Status.FAIL and ": timeout" in r.message

    fake, ctx = healthy()
    fake.claude = lambda command: (Behave(out=b"2.1.358 (Claude Code)\n") if "--version" in command
                                   else Behave(hang=True))
    r = by_name(run_checks(ctx))["model-canary"]
    assert r.status is Status.FAIL and "injector unreachable" in r.message


def test_probe_failure_fails_the_canary_before_any_model_call():
    fake, ctx = healthy()
    ctx.stub.probe_error = InjectorUnreachable("the VM cannot reach the model injector on port 4242: 403")
    r = by_name(run_checks(ctx))["model-canary"]
    assert r.status is Status.FAIL and "injector unreachable" in r.message
    assert model_calls(fake) == []
    assert not [n for n in fake.vms if n.startswith("harness-setup-")] and ctx.stub.stopped_with_vms == []


def test_cleanup_after_a_failed_model_call():
    fake, ctx = healthy()
    fake.claude = claude_script(ctx.stub, reply=error_reply("API Error: 404 not_found_error"))
    run_checks(ctx)
    assert not [n for n in fake.vms if n.startswith("harness-setup-")]
    assert ctx.stub.stopped_with_vms == []


def test_canary_is_skipped_when_a_prerequisite_fails():
    fake, ctx = healthy()
    ctx.token_loader = failing_loader(CredentialNotFound("none", "store it"))
    r = by_name(run_checks(ctx))
    assert r["model-canary"].status is Status.SKIP and "credential" in r["model-canary"].message
    assert model_calls(fake) == [] and not ctx.stub.probed

    fake, ctx = healthy()
    fake.policy_doc = {"rules": []}
    r = by_name(run_checks(ctx))
    assert r["deny-all"].status is Status.FAIL and r["model-canary"].status is Status.SKIP


def test_a_different_claude_version_warns_but_passes():
    fake, ctx = healthy()
    fake.claude = claude_script(ctx.stub, version="2.2.0 (Claude Code)")
    results = run_checks(ctx)
    r = by_name(results)["model-canary"]
    assert r.status is Status.WARN and "2.2.0" in r.message and "untested" in r.message
    assert all(m in r.message for m in PINNED_MODELS) and exit_code(results) == 0


def test_unreadable_claude_version_warns():
    fake, ctx = healthy()
    fake.claude = claude_script(ctx.stub, version="???")
    assert by_name(run_checks(ctx))["model-canary"].status is Status.WARN


def test_setup_output_never_contains_the_token_or_the_run_secret():
    fake, ctx = healthy()
    fake.claude = claude_script(ctx.stub, reply=error_reply(f"Failed to authenticate with {FAKE_SECRET}: 401"))
    out = io.StringIO()
    setup_command(out, ctx)
    text = out.getvalue()
    assert REAL not in text and FAKE_SECRET not in text and "<run secret>" in text


# -- the cheap flag (change s8-doctor-and-init) ------------------------------------------------------

def test_only_the_vm_and_model_checks_are_not_cheap_and_the_order_is_unchanged():
    assert [c.name for c in REGISTRY if not c.cheap] == ["smoke-test", "model-canary"]
    names = [c.name for c in REGISTRY]
    assert names.index("smoke-test") < names.index("leftover-vms") and names.index("credential") < names.index("model-canary")


def test_a_check_is_cheap_unless_it_says_otherwise():
    from harness.sandbox.setup import register
    before = len(REGISTRY)
    try:
        register("tmp-a")(lambda c: CheckResult(Status.PASS, "x"))
        register("tmp-b", cheap=False)(lambda c: CheckResult(Status.PASS, "x"))
        assert [(c.name, c.cheap) for c in REGISTRY[before:]] == [("tmp-a", True), ("tmp-b", False)]
    finally:
        del REGISTRY[before:]
