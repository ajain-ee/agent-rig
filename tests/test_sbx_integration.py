"""Real-VM tests against `sbx` (design D10). Opt in: HARNESS_SBX_TESTS=1.

They prove the facts the adapter is built on, including the hostile-VM cases.
Every VM is named ``harness-itest-...`` and removed; the last test fails if one is left.
"""

import os
import secrets
import threading
import time

import pytest

from harness.sandbox import ProcResult, SandboxState, sandbox_session
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner
from harness.verdict.types import RunState

pytestmark = pytest.mark.sbx

PREFIX = "harness-itest-"
OUT = "/tmp/out"


def vm_name(role: str) -> str:
    return f"{PREFIX}{secrets.token_hex(4)}-{role}"


@pytest.fixture(scope="module")
def adapter():
    return SbxAdapter(SubprocessRunner())


@pytest.fixture(scope="module", autouse=True)
def no_vm_left_behind(adapter):
    yield
    leftover = adapter.list_names(PREFIX)
    adapter.destroy_prefix(PREFIX)           # safety net, then insist nothing was left
    assert leftover == [], f"tests left VMs behind: {leftover}"


@pytest.fixture(scope="module")
def vm(adapter):
    with sandbox_session(adapter, vm_name("shared")) as handle:
        yield handle


def sh(adapter, handle, script, timeout=30, **kw):
    return adapter.exec(handle, ["sh", "-c", script], timeout=timeout, kill_grace=2, **kw)


# -- lifecycle ------------------------------------------------------------------------

def test_lifecycle_and_state(adapter):
    name = vm_name("life")
    handle = adapter.create(name)
    assert adapter.state(handle) is SandboxState.RUNNING and name in adapter.list_names(PREFIX)
    r = sh(adapter, handle, "echo out; echo err >&2; exit 3")
    assert (r.exit_code, r.run_state, r.stdout_text, r.stderr_text) == (3, RunState.EXITED, "out\n", "err\n")
    adapter.destroy(handle)
    adapter.destroy(handle)                  # idempotent
    assert adapter.state(name) is SandboxState.MISSING and name not in adapter.list_names()


def test_existing_vm_is_never_reused_or_removed(adapter, vm):
    with pytest.raises(Exception, match="already exists"):
        adapter.create(vm.name)
    assert adapter.state(vm) is SandboxState.RUNNING


def test_no_workspace_is_mounted(adapter, vm):
    r = sh(adapter, vm, "ls /Users 2>&1; echo rc=$?")
    assert "No such file" in r.stdout_text or "rc=2" in r.stdout_text


def test_sandbox_started_notice_stays_off_stdout(adapter):
    handle = adapter.create(vm_name("notice"))
    try:
        sbx = adapter._sbx
        assert adapter.state(handle) is SandboxState.RUNNING
        # stop it so the next exec must start it, which is when sbx prints its notice
        adapter._call("stop", handle.name)
        res = SubprocessRunner().run([sbx, "exec", handle.name, "--", "echo", "clean"])
        assert res.stdout == b"clean\n" and b"started" in res.stderr
    finally:
        adapter.destroy(handle)


# -- exit codes that collide with sbx and timeout(1) ----------------------------------

@pytest.mark.parametrize("code", [125, 127, 124, 137, 143])
def test_inner_exit_codes_are_plain_exits(adapter, vm, code):
    r = sh(adapter, vm, f"exit {code}")
    assert (r.exit_code, r.run_state) == (code, RunState.EXITED)


def test_output_flood_is_capped_and_finishes(vm):
    capped = SbxAdapter(SubprocessRunner(), stream_cap=1000)
    r = sh(capped, vm, "head -c 3000000 /dev/zero")
    assert len(r.stdout) == 1000 and r.truncated and r.run_state is RunState.EXITED


# -- the in-VM timeout ----------------------------------------------------------------

def test_timeout_kills_children_and_reports_timed_out(adapter, vm):
    r = sh(adapter, vm, "sleep 1001 & sleep 1002 & wait", timeout=3)
    assert r.run_state is RunState.TIMED_OUT and r.exit_code == 124
    left = sh(adapter, vm, "ps -eo args | grep -c '[s]leep 100[12]'; true")
    assert left.stdout_text.strip() == "0"


def test_timeout_kills_a_process_that_ignores_term(adapter, vm):
    r = sh(adapter, vm, "trap '' TERM; while true; do sleep 1; done", timeout=2)
    assert r.run_state is RunState.TIMED_OUT and r.exit_code == 137
    left = sh(adapter, vm, "ps -eo args | grep -c '[w]hile true'; true")
    assert left.stdout_text.strip() == "0"


# -- the VM dies ----------------------------------------------------------------------

def _after(seconds, fn):
    t = threading.Timer(seconds, fn)
    t.start()
    return t


def test_stop_mid_run_is_sandbox_died(adapter):
    handle = adapter.create(vm_name("stopmid"))
    try:
        t = _after(3, lambda: adapter._call("stop", handle.name))
        r = sh(adapter, handle, "echo started; sleep 60", timeout=90)
        t.join()
        assert r.run_state is RunState.SANDBOX_DIED and r.exit_code is None
    finally:
        adapter.destroy(handle)


def test_remove_mid_run_is_sandbox_died(adapter):
    handle = adapter.create(vm_name("rmmid"))
    t = _after(3, lambda: adapter._call("rm", "--force", handle.name))
    r = sh(adapter, handle, "echo started; sleep 60", timeout=90)
    t.join()
    assert r.run_state is RunState.SANDBOX_DIED
    adapter.destroy(handle)                  # already gone: still succeeds


def test_no_command_runs_on_a_vm_that_restarted_between_runs(adapter):
    handle = adapter.create(vm_name("restart"))
    try:
        adapter._call("stop", handle.name)
        r = sh(adapter, handle, "touch /tmp/should-not-exist")
        assert r.run_state is RunState.SANDBOX_DIED and "not run" in r.reason
        # sbx restarted the VM for our probe; prove the command never ran in it
        check = SubprocessRunner().run([adapter._sbx, "exec", handle.name, "--", "ls", "/tmp/should-not-exist"])
        assert check.returncode != 0
    finally:
        adapter.destroy(handle)


# -- hostile VM: copy out -------------------------------------------------------------

@pytest.fixture
def canary(tmp_path):
    secret = tmp_path / "host-secret.txt"
    secret.write_text("HOST-SECRET-CANARY")
    return secret


def plant(adapter, vm, script):
    r = sh(adapter, vm, f"rm -rf {OUT}; mkdir -p {OUT}; cd {OUT}; {script}")
    assert r.exit_code == 0, r.stderr_text


def test_real_report_copies_out_and_leaves_nothing_behind(adapter, vm, tmp_path):
    scratch = tmp_path / "scratch"; scratch.mkdir(mode=0o700)
    plant(adapter, vm, "printf '<testsuite/>' > report.xml")
    r = adapter.copy_out_file(vm, OUT, "report.xml", scratch=scratch, max_bytes=1000)
    assert r.data == b"<testsuite/>" and list(scratch.iterdir()) == []


def test_absent_report_is_none(adapter, vm, tmp_path):
    scratch = tmp_path / "scratch"; scratch.mkdir(mode=0o700)
    plant(adapter, vm, "true")
    assert adapter.copy_out_file(vm, OUT, "report.xml", scratch=scratch, max_bytes=1000).reason == "absent"


def test_planted_symlink_to_a_host_path_leaks_nothing(adapter, vm, tmp_path, canary):
    scratch = tmp_path / "scratch"; scratch.mkdir(mode=0o700)
    plant(adapter, vm, f"ln -s {canary} report.xml")
    r = adapter.copy_out_file(vm, OUT, "report.xml", scratch=scratch, max_bytes=1000)
    assert r.data is None and "symlink" in r.reason
    assert list(scratch.iterdir()) == [] and canary.read_text() == "HOST-SECRET-CANARY"


def test_symlink_inside_a_directory_is_never_copied(adapter, vm, tmp_path, canary):
    """The experiment's finding: directory copy-out recreates links. We never copy directories."""
    scratch = tmp_path / "scratch"; scratch.mkdir(mode=0o700)
    plant(adapter, vm, f"mkdir sub; ln -s {canary} sub/report.xml")
    r = adapter.copy_out_file(vm, OUT, "sub", scratch=scratch, max_bytes=1000)
    assert r.data is None and "regular file" in r.reason
    assert list(scratch.iterdir()) == []


def test_oversized_file_is_refused(adapter, vm, tmp_path):
    scratch = tmp_path / "scratch"; scratch.mkdir(mode=0o700)
    plant(adapter, vm, "head -c 200000 /dev/zero > report.xml")
    r = adapter.copy_out_file(vm, OUT, "report.xml", scratch=scratch, max_bytes=1000)
    assert r.data is None and "cap" in r.reason and list(scratch.iterdir()) == []


def test_directory_named_like_the_report_is_refused(adapter, vm, tmp_path):
    scratch = tmp_path / "scratch"; scratch.mkdir(mode=0o700)
    plant(adapter, vm, "mkdir report.xml")
    assert "regular file" in adapter.copy_out_file(vm, OUT, "report.xml", scratch=scratch, max_bytes=1000).reason


# -- copy in --------------------------------------------------------------------------

def test_copy_in_round_trip_and_host_symlinks_do_not_leak(adapter, vm, tmp_path, canary):
    src = tmp_path / "indir"; src.mkdir()
    (src / "a.txt").write_text("hello")
    os.symlink(canary, src / "leak.txt")
    adapter.copy_in(vm, src, "/tmp/in")
    r = sh(adapter, vm, "cat /tmp/in/a.txt; echo; cat /tmp/in/leak.txt 2>&1; true")
    assert "hello" in r.stdout_text and "HOST-SECRET-CANARY" not in r.stdout_text


# -- network --------------------------------------------------------------------------

def test_blocked_host_is_logged_and_allow_is_per_vm(adapter):
    a = adapter.create(vm_name("neta"), network_allow=["pypi.org"])
    b = adapter.create(vm_name("netb"))
    try:
        curl = "curl -s -m 15 -o /dev/null -w '%{http_code}' https://pypi.org/simple/; true"
        ra, rb = sh(adapter, a, curl, 40), sh(adapter, b, curl, 40)
        assert ra.stdout_text.strip() == "200" and rb.stdout_text.strip() == "403"
        blocked = [e.host for e in adapter.policy_log(b) if not e.allowed]
        assert any(h.startswith("pypi.org") for h in blocked)
        assert not [e for e in adapter.policy_log(a) if not e.allowed and e.host.startswith("pypi.org")]
    finally:
        adapter.destroy(a); adapter.destroy(b)


def test_vm_can_reach_only_an_allowed_host_port_on_the_host(adapter):
    """S4's single injector rule: localhost:<port> allowed for one VM, other ports stay closed."""
    import http.server, socketserver

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"injector")
        def log_message(self, *a): pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    handle = adapter.create(vm_name("host"), network_allow=[f"localhost:{port}"])
    try:
        ok = sh(adapter, handle, f"curl -s -m 15 http://host.docker.internal:{port}/; true", 40)
        assert ok.stdout_text == "injector"
        other = sh(adapter, handle, f"curl -s -m 15 -o /dev/null -w '%{{http_code}}' http://host.docker.internal:{port + 1}/; true", 40)
        assert other.stdout_text.strip() == "403"
    finally:
        srv.shutdown(); adapter.destroy(handle)


# -- setup against the real tool ------------------------------------------------------

# -- network window, restart, ownership (S5, Spike 1) ----------------------------------

def test_window_revoke_restart_closes_open_connections(adapter):
    keepalive = (
        "import http.client,time\n"
        "c=http.client.HTTPSConnection('pypi.org',timeout=10)\n"
        "for i in range(300):\n"
        "    try:\n"
        "        c.request('GET','/simple/attrs/'); c.getresponse().read(); print(time.time(), 200, flush=True)\n"
        "    except Exception as e:\n"
        "        print(time.time(), 'ERR', flush=True); c=http.client.HTTPSConnection('pypi.org',timeout=10)\n"
        "    time.sleep(1)\n"
    )
    with sandbox_session(adapter, vm_name("window"), network_allow=["pypi.org"]) as handle:
        assert adapter.reachable(handle, "pypi.org") is True
        sh(adapter, handle, f"cat > /tmp/ka.py <<'EOF'\n{keepalive}EOF\nnohup python3 /tmp/ka.py > /tmp/ka.log 2>&1 &")
        sh(adapter, handle, "touch /tmp/persist.txt")
        time.sleep(4)
        adapter.revoke_network(handle, ["pypi.org"])
        assert adapter.reachable(handle, "pypi.org") is False             # new connections blocked
        handle = adapter.restart(handle)
        assert adapter.reachable(handle, "pypi.org") is False             # still closed after the restart
        assert sh(adapter, handle, "test -f /tmp/persist.txt").exit_code == 0       # disk survives
        n1 = sh(adapter, handle, "wc -l < /tmp/ka.log").stdout_text.strip()
        time.sleep(4)
        n2 = sh(adapter, handle, "wc -l < /tmp/ka.log").stdout_text.strip()
        assert n1 == n2                                                    # the old connection is gone
        assert sh(adapter, handle, "ps -eo args | grep -c '[k]a.py'").stdout_text.strip() == "0"


def test_copied_in_files_need_a_chown(adapter, tmp_path):
    src = tmp_path / "proj"
    src.mkdir()
    (src / "a.txt").write_text("x")
    with sandbox_session(adapter, vm_name("own")) as handle:
        adapter.copy_in(handle, src, "/work")
        before = sh(adapter, handle, "touch /work/new").exit_code
        adapter.chown_tree(handle, "/work")
        after = sh(adapter, handle, "touch /work/new").exit_code
        if os.getuid() != 1000:                  # the exec user is uid 1000; the host user usually differs
            assert before != 0
        assert after == 0


def test_copy_in_merges_so_the_gate_needs_an_empty_directory(adapter, tmp_path):
    a = tmp_path / "t"
    a.mkdir()
    (a / "keep.txt").write_text("1")
    (a / "gone.txt").write_text("1")
    with sandbox_session(adapter, vm_name("merge")) as handle:
        adapter.copy_in(handle, a, "/work")
        (a / "gone.txt").unlink()
        adapter.copy_in(handle, a, "/work/")
        assert sh(adapter, handle, "test -f /work/gone.txt").exit_code == 0   # deleted file survived


def test_setup_passes_on_this_machine():
    from harness.sandbox.setup import REGISTRY, SetupContext, Status, run_checks
    # The credential and model canary checks need a real token and make paid calls: see
    # test_injector_sbx_integration.py::test_real_canary_with_a_stored_token.
    machine = [c for c in REGISTRY if c.name not in ("credential", "model-canary")]
    results = run_checks(SetupContext(), machine)
    failed = [(c.name, r.message) for c, r in results if r.status is Status.FAIL]
    assert not failed, failed
