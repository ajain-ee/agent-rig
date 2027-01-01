"""Real-VM tests for the writer's tree and extraction (design D1, D2). Opt in: HARNESS_SBX_TESTS=1.

No model is called: the agent's edits are made with shell commands. VMs are named ``harness-<run id>-writer``
and removed; the last fixture fails if one is left.
"""

import subprocess

import pytest

from conftest import _ENV, commit_all, git, write_files
from fakeinj import FakeInjector
from hostcat import approve
from harness import runstore
from harness.gate.intake import extract_command, prepare_candidate
from harness.policy import Policy, Source
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner
from harness.writer.extract import extract_patch
from harness.writer.vm import writer_vm

pytestmark = pytest.mark.sbx


@pytest.fixture(scope="module")
def adapter():
    return SbxAdapter(SubprocessRunner())


@pytest.fixture(scope="module", autouse=True)
def no_vm_left_behind(adapter):
    before = set(adapter.list_names("harness-"))
    yield
    left = set(adapter.list_names("harness-")) - before
    for name in left:
        adapter.destroy(name)
    assert not left, f"tests left VMs behind: {sorted(left)}"


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True, env=_ENV)
    write_files(root, {"src/calc.py": "def add(a, b):\n    return a + b\n", "tests/test_calc.py": "def test_x():\n    pass\n",
                       "conftest.py": "# base\n", ".gitignore": "__pycache__/\n"})
    return root, commit_all(root)


def sh(adapter, vm, script, t=60):
    res = adapter.exec(vm.handle, ["sh", "-c", script], timeout=t, workdir="/work")
    assert res.exit_code == 0, (script, res.stderr_text)
    return res.stdout_text.strip()


def test_tree_copy_in_keeps_the_local_repo_and_extraction_matches_a_host_diff(adapter, project, tmp_path):
    root, sha = project
    run = runstore.start_run(tmp_path / "home", "t", sha, root)
    policy = Policy(Source.DECLARED, "p" * 64, checks=())
    with writer_vm(adapter, run, policy, FakeInjector(), root) as vm:
        assert sh(adapter, vm, "git rev-list --count HEAD") == "1"
        assert sh(adapter, vm, "git rev-parse HEAD") == vm.baseline_sha
        assert sh(adapter, vm, "git status --porcelain") == ""

        assert extract_patch(adapter, vm) == b""                                  # nothing changed

        sh(adapter, vm, "printf 'def add(a, b):\\n    return a + b + 0\\n' > src/calc.py; printf 'n = 1\\n' > src/new.py")
        sh(adapter, vm, "mkdir -p .venv/lib && echo x > .venv/lib/a.py && mkdir -p node_modules/m && echo x > node_modules/m/i.js")
        sh(adapter, vm, "echo '# edited' >> conftest.py")                       # a protected path
        patch = extract_patch(adapter, vm)

        # the agent commits and resets inside the VM: the diff base is still the recorded baseline
        sh(adapter, vm, "git add -A && git -c user.email=a@b -c user.name=x commit -qm agent && git reset -q --hard HEAD")
        assert extract_patch(adapter, vm) == patch

    host = tmp_path / "host-work"
    subprocess.run(["git", "clone", "-q", str(root), str(host)], check=True, env=_ENV)
    write_files(host, {"src/calc.py": "def add(a, b):\n    return a + b + 0\n", "src/new.py": "n = 1\n"})
    (host / "conftest.py").write_text("# base\n# edited\n")
    expected = subprocess.run(extract_command(sha), cwd=host, capture_output=True, check=True, env=_ENV).stdout
    assert patch == expected
    assert b".venv" not in patch and b"node_modules" not in patch and b"src/new.py" in patch
    with prepare_candidate(root, sha, patch, scanner=None) as cand:
        assert {c.path for c in cand.result.changes} == {"src/calc.py", "src/new.py"}
        assert cand.result.restored == ("conftest.py",)


# -- idle restart between sessions (change writer-vm-idle-restart) ------------------------------------------------

from harness.sandbox.base import RunState                      # noqa: E402
from harness.writer.vm import WriterSetupError, ensure_ready    # noqa: E402

REG = ("pypi.org", "files.pythonhosted.org")


def test_an_idle_restart_is_accepted_with_the_window_closed_and_the_disk_kept(adapter, project, tmp_path):
    root, sha = project
    approve(tmp_path / "home")
    run = runstore.start_run(tmp_path / "home", "t", sha, root)
    policy = Policy(Source.DECLARED, "p" * 64, checks=(), install="true", network_registries=REG)
    inj = FakeInjector()
    with writer_vm(adapter, run, policy, inj, root) as vm:
        sh(adapter, vm, "echo kept > /work/marker")
        adapter._call("stop", vm.handle.name)                                  # what the idle stop does
        stale = adapter.exec(vm.handle, ["true"], timeout=30)                  # the next exec starts it again
        assert stale.run_state is RunState.SANDBOX_DIED and "restarted before the run" in stale.reason
        new = ensure_ready(adapter, vm, inj, REG, run.log)
        assert new.handle.boot_id != vm.handle.boot_id
        assert adapter.exec(new.handle, ["cat", "/work/marker"], timeout=30).stdout_text.strip() == "kept"
        assert not adapter.reachable(new.handle, "pypi.org")
        assert "writer.reattached" in (run.path / "run.jsonl").read_text()


def test_a_restarted_vm_with_an_open_install_window_is_refused(adapter, project, tmp_path):
    root, sha = project
    approve(tmp_path / "home")
    run = runstore.start_run(tmp_path / "home", "t", sha, root)
    policy = Policy(Source.DECLARED, "p" * 64, checks=(), install="true", network_registries=REG)
    inj = FakeInjector()
    with writer_vm(adapter, run, policy, inj, root) as vm:
        adapter.allow_network(vm.handle, ["pypi.org"])                         # something reopened the window
        adapter._call("stop", vm.handle.name)
        with pytest.raises(WriterSetupError, match="pypi.org is reachable"):
            ensure_ready(adapter, vm, inj, REG)
