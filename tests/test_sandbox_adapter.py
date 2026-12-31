"""Spec: sandbox-adapter (lifecycle, naming, capabilities, network, events)."""

import pytest

from fakesbx import FakeSbx
from harness.sandbox import (HARNESS_REQUIRED, Capability, CapabilityError, SandboxError,
                             SandboxState, require, sandbox_name, sandbox_session, validate_name)
from harness.sandbox.sbx import SbxAdapter

RUN_ID = "20261226T063000Z-ab12cd34"
NAME = f"harness-{RUN_ID}-verifier-1"


def make(events=None):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock, on_event=(lambda e, **f: events.append((e, f))) if events is not None else None)
    return fake, adapter


# -- naming --------------------------------------------------------------------------

def test_sandbox_name_format_and_length():
    assert sandbox_name(RUN_ID, "verifier", 1) == NAME
    assert sandbox_name(RUN_ID, "writer") == f"harness-{RUN_ID}-writer"
    assert len(NAME) <= 63


@pytest.mark.parametrize("bad", ["", "Verifier", "a b", "-x", "x-", "x/y"])
def test_bad_role_refused(bad):
    with pytest.raises(ValueError):
        sandbox_name(RUN_ID, bad)


@pytest.mark.parametrize("bad", ["other-name", "harness-", "harness-a b", "harness-" + "x" * 60, "harness-x/y", "harness-x-"])
def test_bad_name_refused(bad):
    with pytest.raises(ValueError):
        validate_name(bad)


# -- lifecycle -----------------------------------------------------------------------

def test_create_exec_destroy_lifecycle():
    fake, adapter = make()
    handle = adapter.create(NAME)
    assert NAME in fake.vms and handle.boot_id == fake.vms[NAME].boot_id
    assert adapter.state(handle) is SandboxState.RUNNING
    adapter.destroy(handle)
    assert NAME not in fake.vms
    assert adapter.state(NAME) is SandboxState.MISSING


def test_create_uses_no_workspace_mount():
    fake, adapter = make()
    adapter.create(NAME)
    create = fake.commands("create")[0]
    assert create == ["sbx", "create", "--name", NAME, "shell"]


def test_events_logged_before_create_then_after():
    events = []
    fake, adapter = make(events)
    seen_before_create = []
    real_create = fake._create

    def spy(*a, **k):
        seen_before_create.extend(e for e, _ in events)
        return real_create(*a, **k)

    fake._create = spy
    handle = adapter.create(NAME)
    assert seen_before_create == ["sandbox.creating"]
    adapter.destroy(handle)
    assert [e for e, _ in events] == ["sandbox.creating", "sandbox.created", "sandbox.destroyed"]
    assert all(f["name"] == NAME for _, f in events)


def test_name_logged_even_when_create_fails():
    events = []
    fake, adapter = make(events)
    fake.create_rc = 1
    with pytest.raises(SandboxError):
        adapter.create(NAME)
    assert ("sandbox.creating", {"name": NAME, "agent": "shell"}) in events


def test_failed_create_cleans_up_the_name():
    fake, adapter = make()
    fake.probe_failures = 1  # the VM exists but its boot id cannot be read
    with pytest.raises(SandboxError, match="boot id"):
        adapter.create(NAME)
    assert NAME not in fake.vms


def test_destroy_twice_succeeds():
    events = []
    fake, adapter = make(events)
    handle = adapter.create(NAME)
    adapter.destroy(handle)
    adapter.destroy(handle)
    destroyed = [f for e, f in events if e == "sandbox.destroyed"]
    assert [f["already_gone"] for f in destroyed] == [False, True]


def test_destroy_failure_is_logged_and_raised():
    events = []
    fake, adapter = make(events)
    handle = adapter.create(NAME)
    fake.rm_rc = 1
    with pytest.raises(SandboxError):
        adapter.destroy(handle)
    assert events[-1][0] == "sandbox.destroy_failed"


def test_session_destroys_on_exit_and_on_error():
    fake, adapter = make()
    with sandbox_session(adapter, NAME):
        assert NAME in fake.vms
    assert NAME not in fake.vms
    with pytest.raises(RuntimeError, match="boom"):
        with sandbox_session(adapter, NAME):
            raise RuntimeError("boom")
    assert NAME not in fake.vms


def test_session_destroys_on_keyboard_interrupt():
    fake, adapter = make()
    with pytest.raises(KeyboardInterrupt):
        with sandbox_session(adapter, NAME):
            raise KeyboardInterrupt
    assert NAME not in fake.vms


def test_session_destroy_failure_does_not_hide_the_original_error():
    fake, adapter = make()
    with pytest.raises(RuntimeError, match="boom"):
        with sandbox_session(adapter, NAME):
            fake.rm_rc = 1
            raise RuntimeError("boom")


def test_prefix_cleanup_removes_orphans_and_returns_names():
    fake, adapter = make()
    for n in ("harness-a-writer", "harness-b-verifier-1", "someone-elses-vm"):
        fake.add_vm(n)
    removed = adapter.destroy_prefix("harness-")
    assert removed == ["harness-a-writer", "harness-b-verifier-1"]
    assert list(fake.vms) == ["someone-elses-vm"]


def test_prefix_cleanup_tries_all_then_reports_failure():
    fake, adapter = make()
    fake.add_vm("harness-a")
    fake.rm_rc = 1
    with pytest.raises(SandboxError):
        adapter.destroy_prefix("harness-")


def test_state_reports_stopped():
    fake, adapter = make()
    handle = adapter.create(NAME)
    fake.vms[NAME].state = "stopped"
    assert adapter.state(handle) is SandboxState.STOPPED


def test_list_names_filters_by_prefix():
    fake, adapter = make()
    fake.add_vm("harness-x"); fake.add_vm("other")
    assert adapter.list_names("harness-") == ["harness-x"]
    assert adapter.list_names() == ["harness-x", "other"]


# -- capabilities --------------------------------------------------------------------

def test_sbx_meets_the_harness_requirements():
    _, adapter = make()
    require(adapter)  # does not raise


def test_subscription_credential_injection_is_not_declared():
    _, adapter = make()
    assert Capability.SUBSCRIPTION_CREDENTIAL_INJECTION not in adapter.capabilities()


def test_missing_capability_is_named():
    class Weak:
        def capabilities(self):
            return frozenset({Capability.OWN_KERNEL})

    with pytest.raises(CapabilityError) as info:
        require(Weak())
    assert {c for c in info.value.missing} == HARNESS_REQUIRED - {Capability.OWN_KERNEL}
    assert "egress-allowlist" in str(info.value) and "per-sandbox-network" in str(info.value)


# -- network -------------------------------------------------------------------------

def test_network_allow_applies_to_one_vm_before_any_exec():
    fake, adapter = make()
    adapter.create(NAME, network_allow=["pypi.org", "localhost:8765"])
    allows = fake.commands("policy")
    assert [c[-1] for c in allows] == ["pypi.org", "localhost:8765"]
    assert all(c[c.index("--sandbox") + 1] == NAME for c in allows)
    first_exec = next(i for i, c in enumerate(fake.calls) if c[1] == "exec")
    assert fake.calls.index(allows[-1]) < first_exec
    other = adapter.create(f"harness-{RUN_ID}-verifier-2")
    assert fake.vms[other.name].allows == []


def test_failed_network_rule_destroys_the_vm():
    fake, adapter = make()
    real = fake._policy
    fake._policy = lambda *a, **k: __import__("harness.sandbox.base", fromlist=["ProcResult"]).ProcResult(1, b"", b"error: refused\n")
    with pytest.raises(SandboxError, match="cannot allow"):
        adapter.create(NAME, network_allow=["x.org"])
    assert NAME not in fake.vms


def test_policy_log_returns_blocked_and_allowed():
    fake, adapter = make()
    handle = adapter.create(NAME)
    fake.vms[NAME].log = {
        "allowed": [{"host": "pypi.org:443", "rule": "r1", "reason": "", "count": 2, "first_seen": "a", "last_seen": "b"}],
        "blocked": [{"host": "evil.example:443", "rule": "no applicable policies", "reason": "No matching allow rule (default deny)", "count": 1}],
    }
    log = adapter.policy_log(handle)
    assert [(e.host, e.allowed, e.count) for e in log] == [("pypi.org:443", True, 2), ("evil.example:443", False, 1)]
    assert log[1].reason.startswith("No matching")


# -- interrupts ----------------------------------------------------------------------

def test_sigterm_inside_a_session_destroys_the_vm():
    import signal
    from harness.sandbox.signals import SIGTERM_EXIT, terminate_as_exception

    fake, adapter = make()
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(SystemExit) as info:
        with terminate_as_exception():
            with sandbox_session(adapter, NAME):
                signal.raise_signal(signal.SIGTERM)
    assert info.value.code == SIGTERM_EXIT == 143
    assert NAME not in fake.vms
    assert signal.getsignal(signal.SIGTERM) is before   # handler restored


def test_sigint_inside_a_session_destroys_the_vm():
    import signal
    fake, adapter = make()
    with pytest.raises(KeyboardInterrupt):
        with sandbox_session(adapter, NAME):
            signal.raise_signal(signal.SIGINT)
    assert NAME not in fake.vms


# -- never destroy what we did not create ---------------------------------------------

def test_create_refuses_an_existing_name_and_leaves_that_vm_alone():
    events = []
    fake, adapter = make(events)
    existing = fake.add_vm(NAME)
    with pytest.raises(SandboxError, match="already exists"):
        adapter.create(NAME)
    assert fake.vms[NAME] is existing
    assert not fake.commands("create") and not fake.commands("rm")


def test_failed_create_that_left_a_partial_vm_removes_it():
    fake, adapter = make()
    real = fake._create

    def partial(args, *a, **k):
        real(args, *a, **k)
        from harness.sandbox import ProcResult
        return ProcResult(1, b"", b"error: image pull failed\n")

    fake._create = partial
    with pytest.raises(SandboxError, match="create failed"):
        adapter.create(NAME)
    assert NAME not in fake.vms


# -- network window, restart, ownership (S5; design D2, D13) -------------------------------

REG = ["pypi.org", "files.pythonhosted.org"]


def test_allow_after_create_and_revoke():
    events = []
    fake, adapter = make(events)
    h = adapter.create(NAME)
    adapter.allow_network(h, REG)
    assert fake.vms[NAME].allows == REG
    adapter.revoke_network(h, REG)
    assert fake.vms[NAME].allows == []
    assert ("sandbox.network_revoked", {"name": NAME, "resources": REG}) in events
    assert fake.commands("rm")[0][:8] == ["sbx", "policy", "rm", "network", "--force", "--sandbox", NAME, "--resource"]


def test_revoke_twice_and_missing_rule_succeed():
    fake, adapter = make()
    h = adapter.create(NAME)
    adapter.allow_network(h, ["pypi.org"])
    adapter.revoke_network(h, ["pypi.org"])
    adapter.revoke_network(h, ["pypi.org"])
    adapter.revoke_network(h, ["never-added.example"])


def test_revoke_real_failure_raises():
    fake, adapter = make()
    h = adapter.create(NAME)
    adapter.allow_network(h, ["pypi.org"])
    fake.rm_rule_rc = 3
    with pytest.raises(SandboxError):
        adapter.revoke_network(h, ["pypi.org"])


def test_revoke_leaves_global_rules_alone():
    fake, adapter = make()
    h = adapter.create(NAME)
    adapter.revoke_network(h, ["pypi.org"])
    assert all("--sandbox" in c for c in fake.commands("rm"))


def test_allow_failure_raises():
    fake, adapter = make()
    h = adapter.create(NAME)
    fake.vms.pop(NAME)
    with pytest.raises(SandboxError):
        adapter.allow_network(h, ["pypi.org"])


def test_reachable_reflects_rules():
    fake, adapter = make()
    h = adapter.create(NAME)
    assert adapter.reachable(h, "pypi.org") is False
    adapter.allow_network(h, ["pypi.org"])
    assert adapter.reachable(h, "pypi.org") is True
    adapter.revoke_network(h, ["pypi.org"])
    assert adapter.reachable(h, "pypi.org") is False


def test_reachable_raises_when_vm_cannot_be_asked():
    fake, adapter = make()
    h = adapter.create(NAME)
    fake.vms.pop(NAME)
    with pytest.raises(SandboxError):
        adapter.reachable(h, "pypi.org")


@pytest.mark.parametrize("bad", ["", "a b", "x;rm", "$(id)", "a/b"])
def test_reachable_refuses_odd_hosts(bad):
    fake, adapter = make()
    h = adapter.create(NAME)
    with pytest.raises(ValueError):
        adapter.reachable(h, bad)


def test_restart_kills_connections_and_rerecords_boot_id():
    events = []
    fake, adapter = make(events)
    h = adapter.create(NAME)
    vm = fake.vms[NAME]
    vm.files["/work/x"] = ("file", b"data")
    vm.connections.append("pypi.org")
    h2 = adapter.restart(h)
    assert h2.name == NAME and h2.boot_id == vm.boot_id and h2.boot_id != h.boot_id
    assert vm.connections == [] and vm.files["/work/x"] == ("file", b"data")
    assert ("sandbox.restarted", {"name": NAME}) in events


def test_exec_after_restart_is_not_a_death():
    from harness.verdict.types import RunState
    fake, adapter = make()
    h2 = adapter.restart(adapter.create(NAME))
    assert adapter.exec(h2, ["true"], timeout=5).run_state is RunState.EXITED


def test_old_handle_after_restart_is_sandbox_died():
    from harness.verdict.types import RunState
    fake, adapter = make()
    h = adapter.create(NAME)
    adapter.restart(h)
    assert adapter.exec(h, ["true"], timeout=5).run_state is RunState.SANDBOX_DIED


def test_unannounced_restart_is_sandbox_died():
    from harness.verdict.types import RunState
    fake, adapter = make()
    h = adapter.create(NAME)
    fake.vms[NAME].restart()
    assert adapter.exec(h, ["true"], timeout=5).run_state is RunState.SANDBOX_DIED


def test_restart_keeps_network_rules_removed():
    fake, adapter = make()
    h = adapter.create(NAME)
    adapter.allow_network(h, ["pypi.org"])
    adapter.revoke_network(h, ["pypi.org"])
    h = adapter.restart(h)
    assert adapter.reachable(h, "pypi.org") is False


def test_restart_stop_failure_raises():
    fake, adapter = make()
    h = adapter.create(NAME)
    fake.stop_rc = 2
    with pytest.raises(SandboxError):
        adapter.restart(h)


def test_chown_tree_runs_as_root():
    fake, adapter = make()
    h = adapter.create(NAME)
    adapter.chown_tree(h, "/work")
    assert fake.vms[NAME].owner == "agent"
    assert fake.commands("exec")[-1][:4] == ["sbx", "exec", "-u", "root"]


@pytest.mark.parametrize("bad", ["work", "/", "/a/../b", "/a\x00b"])
def test_chown_tree_refuses_unsafe_paths(bad):
    fake, adapter = make()
    h = adapter.create(NAME)
    with pytest.raises(ValueError):
        adapter.chown_tree(h, bad)


# -- agent image (spec: sandbox-adapter, "Agent image on create") ---------------------

def test_default_agent_is_shell():
    fake, adapter = make()
    adapter.create(NAME)
    assert fake.commands("create")[0] == ["sbx", "create", "--name", NAME, "shell"]
    assert fake.vms[NAME].agent == "shell"


def test_claude_agent_is_created_with_no_workspace_path():
    fake, adapter = make()
    adapter.create(NAME, agent="claude")
    assert fake.commands("create")[0] == ["sbx", "create", "--name", NAME, "claude"]
    assert fake.vms[NAME].agent == "claude"


@pytest.mark.parametrize("agent", [
    "git+https://example.com/kit", "./local-kit", "../kit.zip", "oci://example.com/kit:latest",
    "codex", "", "claude ", "claude --foo", "CLAUDE",
])
def test_anything_but_shell_or_claude_is_refused_before_any_sbx_call(agent):
    events = []
    fake, adapter = make(events)
    with pytest.raises(ValueError, match="unsupported sandbox agent"):
        adapter.create(NAME, agent=agent)
    assert fake.calls == [] and events == [] and not fake.vms


def test_creating_event_names_the_agent():
    events = []
    fake, adapter = make(events)
    adapter.create(NAME, agent="claude")
    assert events[0] == ("sandbox.creating", {"name": NAME, "agent": "claude"})


def test_sandbox_session_passes_the_agent_through():
    from harness.sandbox import sandbox_session
    fake, adapter = make()
    with sandbox_session(adapter, NAME, agent="claude"):
        assert fake.vms[NAME].agent == "claude"
    assert NAME not in fake.vms


def test_network_allow_still_applies_with_the_claude_agent():
    fake, adapter = make()
    adapter.create(NAME, agent="claude", network_allow=["localhost:54321"])
    assert fake.vms[NAME].allows == ["localhost:54321"]
