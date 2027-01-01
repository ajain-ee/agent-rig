"""Spec: dependency-install (prepare, window ordering, failure mapping)."""

import pytest

from fakesbx import Behave, FakeSbx
from harness.gate.intake import Change
from hostcat import checked_spec
from harness.gate.prepare import (INSTALL_KEY, NetworkNotClosed, PrepareSpec, classify_install,
                                  install_failed_result, lockfile_changed, prepare)
from harness.sandbox import SandboxError
from harness.sandbox.base import ExecResult
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import GateStatus, RunState

NAME = "harness-20261226T063000Z-ab12cd34-verifier-1"
REG = ("pypi.org", "files.pythonhosted.org")
INSTALL_OK = Behave()


def setup(tmp_path):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create(NAME)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "a.txt").write_text("x")
    return fake, adapter, handle, tree


def verbs(fake):
    """The sequence of sbx actions, without boot id probes."""
    out = []
    for c in fake.calls:
        if "cat" in c and "/proc/sys/kernel/random/boot_id" in c:
            continue
        if c[1] == "inspect":
            continue
        if c[1] == "exec":
            if "-u" in c:
                out.append("chown")
            elif any("curl" in a for a in c):
                out.append("probe")
            elif any(a.startswith("test ") for a in c):
                out.append("check-empty")
            elif c[-2:-1] == ["test"] or c[-3:-1] == ["test", "-e"]:
                out.append("exists")
            else:
                out.append("exec")
        elif c[1] == "policy":
            out.append({"allow": "allow", "log": "log"}.get(c[2], "revoke"))
        else:
            out.append(c[1])
    return out


def test_order_copy_chown_allow_install_revoke_restart_probe_hidden(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    hidden = tmp_path / "hidden.py"
    hidden.write_text("secret check")
    spec = checked_spec(install="uv sync --frozen", registries=REG)
    res = prepare(adapter, handle, tree, spec, hidden=[(hidden, "/work/hidden/h.py")])
    allv = verbs(fake)
    seq = allv[allv.index("create") + 1:]
    assert seq[:1] == ["check-empty"]
    body = seq[1:]
    assert body == ["exists", "cp", "exec", "chown", "allow", "allow", "exec", "revoke", "revoke", "stop",
                    "probe", "probe", "log", "cp", "chown"]      # exec, chown: the prelude (apt wait, owned tree)
    assert res.install_ok and res.handle.boot_id != handle.boot_id
    assert fake.vms[NAME].owner == "agent" and "/work/hidden/h.py" in fake.vms[NAME].files


def test_install_runs_from_the_root_directory(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    prepare(adapter, handle, tree, checked_spec(install="make deps", root="backend", registries=REG))
    install_call = [c for c in fake.commands("exec") if "make deps" in c][0]
    assert install_call[install_call.index("-w") + 1] == "/work/backend"


def test_connection_opened_during_install_does_not_survive(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    fake.then(Behave(), Behave(effect=lambda vm: vm.connections.append("pypi.org")))   # check-empty, install
    prepare(adapter, handle, tree, checked_spec(install="x", registries=REG))
    assert fake.vms[NAME].connections == [] and fake.vms[NAME].allows == []


def test_failed_install_still_revokes_restarts_and_skips_hidden_files(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    fake.then(Behave(), Behave(rc=1, err=b"boom: could not resolve"))
    fake.vms[NAME].log["blocked"].append({"host": "production.cloudfront.docker.com:443", "count": 1})
    fake.vms[NAME].log["blocked"].append({"host": f"github.com.{NAME}.docker.internal:443", "count": 1})
    hidden = tmp_path / "h"
    hidden.write_text("x")
    res = prepare(adapter, handle, tree, checked_spec(install="x", registries=REG), hidden=[(hidden, "/work/h")])
    assert not res.install_ok and res.install.exit_code == 1
    assert fake.vms[NAME].allows == [] and "stop" in verbs(fake)
    assert res.blocked_hosts == ("production.cloudfront.docker.com",)
    assert "/work/h" not in fake.vms[NAME].files


def test_window_that_will_not_close_is_infra_and_hidden_files_stay_out(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    fake.rm_noop = True
    hidden = tmp_path / "h"
    hidden.write_text("x")
    with pytest.raises(NetworkNotClosed, match="pypi.org"):
        prepare(adapter, handle, tree, checked_spec(install="x", registries=REG), hidden=[(hidden, "/work/h")])
    assert "/work/h" not in fake.vms[NAME].files


def test_no_install_command_opens_no_window(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    res = prepare(adapter, handle, tree, checked_spec(install=None, registries=REG))
    assert "allow" not in verbs(fake) and "stop" not in verbs(fake) and res.install is None and res.install_ok
    assert res.handle == handle


def test_install_without_registries_runs_closed(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    res = prepare(adapter, handle, tree, checked_spec(install="make deps"))
    assert "allow" not in verbs(fake) and "stop" not in verbs(fake) and res.install_ok


def test_an_existing_destination_is_refused_not_merged(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    fake.then(Behave(rc=1))          # test ! -e /work fails: it exists
    with pytest.raises(SandboxError, match="already exists"):
        prepare(adapter, handle, tree, checked_spec(install="x", registries=REG))
    assert "cp" not in verbs(fake)


def test_vm_death_during_install_is_reported(tmp_path):
    fake, adapter, handle, tree = setup(tmp_path)
    fake.then(Behave(), Behave(effect=lambda vm: vm.restart()))
    res = prepare(adapter, handle, tree, checked_spec(install="x", registries=REG))
    assert res.install.run_state is RunState.SANDBOX_DIED and not res.install_ok


# -- failure mapping -----------------------------------------------------------------

def bad(rc=1, state=RunState.EXITED, err=b"no matching distribution"):
    return ExecResult(None if state is not RunState.EXITED else rc, state, 1.0, b"", err)


@pytest.mark.parametrize("phase,changed,result,kind", [
    ("baseline", False, bad(), "infra"), ("baseline", True, bad(), "infra"),
    ("gate", False, bad(), "infra"), ("gate", True, bad(), "retryable"),
    ("gate", True, bad(state=RunState.SANDBOX_DIED), "infra"),
    ("gate", True, bad(state=RunState.TIMED_OUT), "retryable"),
    ("gate", False, None, "ok"), ("gate", True, ExecResult(0, RunState.EXITED, 1.0), "ok"),
])
def test_install_failure_mapping(phase, changed, result, kind):
    assert classify_install(phase, changed, result).kind == kind


def test_reason_has_a_bounded_tail_and_the_blocked_hosts():
    out = classify_install("baseline", False, bad(err=b"x" * 10_000), ["github.com"])
    assert len(out.reason) < 2300 and "github.com" in out.reason and "install exited 1" in out.reason


def test_red_install_result_goes_to_the_loop_without_judge():
    r = install_failed_result("install exited 1: nope")
    assert r.status is GateStatus.RED and r.failing_set == (INSTALL_KEY,)
    assert r.feedback[0].excerpt == "install exited 1: nope" and not r.feedback[0].hidden


def change(path):
    return Change(path, "M", "100644", "100644", "a" * 40, "b" * 40)


def test_lockfile_change_detection_is_under_root():
    assert lockfile_changed([change("uv.lock")]) == "uv.lock"
    assert lockfile_changed([change("backend/uv.lock")], "backend") == "backend/uv.lock"
    assert lockfile_changed([change("uv.lock")], "backend") is None
    assert lockfile_changed([change("src/uv.lock.py"), change("a/b.txt")]) is None
