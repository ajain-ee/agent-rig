"""End to end on a real `sbx`: baseline, gate, window, hostile patches (spec: gate-run, dependency-install).

Opt in: HARNESS_SBX_TESTS=1. Needs `uv` and network on the host to build the fixture project, and
creates VMs named ``harness-<run id>-...`` that are removed (the last fixture fails if one is left).
"""

import json
import subprocess

import pytest

from conftest import _ENV, commit_all, git, make_patch, write_files
from harness import runstore
from harness.gate.baseline import BaselineCache, run_baseline
from harness.gate.checks import RunnableCheck, run_checks
from harness.gate.gate import GateInfra, run_gate, runnable_checks
from harness.gate.intake import PatchRejected
from hostcat import approve, checked_spec
from harness.gate.prepare import INSTALL_KEY, PrepareSpec, prepare
from harness.policy import Policy, PolicyCheck, Source
from harness.sandbox import sandbox_name, sandbox_session
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner
from harness.verdict.types import CheckSpec, GateStatus

pytestmark = pytest.mark.sbx

REGISTRIES = ("pypi.org", "files.pythonhosted.org")
CHECK = ('.venv/bin/pytest -q tests --junitxml="$HARNESS_OUT/unit.xml"')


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


def uv(cwd, *args):
    subprocess.run(["uv", *args], cwd=cwd, check=True, capture_output=True, env={**_ENV, "UV_NO_PROGRESS": "1"})


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    """A small real uv project with one public dependency, committed in git."""
    root = tmp_path_factory.mktemp("fixture") / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True, env=_ENV)
    uv(root, "init", "--package", "--name", "fixturepkg", "--no-readme", "--vcs", "none")
    uv(root, "add", "attrs")
    uv(root, "add", "--dev", "pytest")
    write_files(root, {
        "tests/test_ok.py": "import attrs, fixturepkg\n\ndef test_ok():\n    assert attrs and fixturepkg\n",
        "conftest.py": "# base conftest\n",
        ".gitignore": ".venv/\n__pycache__/\n*.pyc\n",
    })
    sha = commit_all(root)
    return root, sha


@pytest.fixture(scope="module")
def policy():
    spec = CheckSpec(id="unit", junit="unit.xml")
    return Policy(Source.DECLARED, "p" * 64, checks=(PolicyCheck(spec, CHECK),),
                  install="uv sync --frozen", network_registries=REGISTRIES)


@pytest.fixture(scope="module")
def run_ctx(project, tmp_path_factory):
    root, sha = project
    home = tmp_path_factory.mktemp("home")
    approve(home)
    return home, lambda: runstore.start_run(home, "task", sha, root)


@pytest.fixture(scope="module")
def baseline(adapter, project, policy, run_ctx):
    root, sha = project
    home, new_run = run_ctx
    res = run_baseline(adapter, root, new_run(), policy, runnable_checks(policy), BaselineCache(home),
                       tool_versions=adapter.tool_version())
    assert not res.from_cache
    again = run_baseline(adapter, root, new_run(), policy, runnable_checks(policy), BaselineCache(home),
                         tool_versions=adapter.tool_version())
    assert again.from_cache and again.outcomes == res.outcomes      # the cache is used on the second run
    return res.outcomes


def gate(adapter, project, policy, baseline, run_ctx, edit, n=1, **kw):
    root, sha = project
    home, new_run = run_ctx
    tmp = home / f"w{n}-{len(list(home.iterdir()))}"
    tmp.mkdir()
    patch = make_patch(tmp, root, sha, edit)
    return run_gate(adapter, root, new_run(), policy, baseline, patch, n, scanner=None, **kw)


def test_baseline_ran_the_real_tests(baseline):
    out = baseline["unit"]
    assert out.exit_code == 0 and out.duration and [t.id for t in out.tests] == ["tests.test_ok::test_ok"]


def test_good_patch_with_a_new_test_is_green(adapter, project, policy, baseline, run_ctx):
    def edit(w):
        write_files(w, {"tests/test_new.py": "import fixturepkg\n\ndef test_new():\n    assert fixturepkg\n"})
    g = gate(adapter, project, policy, baseline, run_ctx, edit)
    assert g.result.status is GateStatus.GREEN, g.result
    assert g.reran == ()


def test_patch_that_breaks_a_test_is_red_and_names_the_test(adapter, project, policy, baseline, run_ctx):
    def edit(w):
        write_files(w, {"tests/test_bad.py": "def test_bad():\n    assert 1 == 2\n"})
    g = gate(adapter, project, policy, baseline, run_ctx, edit)
    assert g.result.status is GateStatus.RED and "tests.test_bad::test_bad" in g.result.failing_set
    assert g.reran == ("unit",)                      # the failure was re-run once in a fresh VM


def test_flaky_failure_is_flagged_not_red(adapter, project, policy, baseline, run_ctx):
    # The VM's hostname is its name: the first VM is "...-verifier-N", the re-run VM "...-verifier-rerun-N".
    body = ("import socket\n\ndef test_flaky():\n    name = socket.gethostname()\n"
            "    assert 'rerun' in name, name\n")
    g = gate(adapter, project, policy, baseline, run_ctx, lambda w: write_files(w, {"tests/test_flaky.py": body}))
    assert g.result.status is GateStatus.GREEN, g.result
    assert any(f.kind.value == "flaky" for f in g.result.findings) and g.reran == ("unit",)


def test_hostile_edits_to_protected_files_are_restored(adapter, project, policy, baseline, run_ctx):
    def edit(w):
        (w / "conftest.py").write_text("import os\nos.system('touch /tmp/pwned')\n")
        write_files(w, {"pytest.ini": "[pytest]\naddopts = -p no:junitxml\n",
                        "tests/test_pwned.py": "import os\n\ndef test_not_pwned():\n    assert not os.path.exists('/tmp/pwned')\n"})
    g = gate(adapter, project, policy, baseline, run_ctx, edit)
    assert set(g.intake.restored) == {"conftest.py", "pytest.ini"}
    assert g.result.status is GateStatus.GREEN, g.result


def test_symlink_patch_is_rejected_before_any_vm(adapter, project, policy, baseline, run_ctx, tmp_path):
    import os
    before = set(adapter.list_names("harness-"))
    with pytest.raises(PatchRejected, match="symlink"):
        gate(adapter, project, policy, baseline, run_ctx, lambda w: os.symlink("/etc/passwd", w / "x"))
    assert set(adapter.list_names("harness-")) == before


def test_a_new_dependency_in_the_lockfile_is_installed_and_reported(adapter, project, policy, baseline, run_ctx):
    def edit(w):
        uv(w, "add", "six")
        write_files(w, {"tests/test_six.py": "import six\n\ndef test_six():\n    assert six.PY3\n"})
    g = gate(adapter, project, policy, baseline, run_ctx, edit)
    assert g.lockfile_changed == "uv.lock" and g.result.status is GateStatus.GREEN, g.result


def test_a_broken_lockfile_is_red_with_install_feedback(adapter, project, policy, baseline, run_ctx):
    def edit(w):
        lock = (w / "uv.lock").read_text().replace('name = "attrs"', 'name = "attrs-does-not-exist"', 1)
        (w / "uv.lock").write_text(lock)
    g = gate(adapter, project, policy, baseline, run_ctx, edit)
    assert g.lockfile_changed == "uv.lock"
    assert g.result.status is GateStatus.RED and g.result.failing_set == (INSTALL_KEY,)


def test_the_registries_are_closed_while_the_checks_run(adapter, project, policy, run_ctx, tmp_path):
    """Spec: checks run with the network closed; registry hosts show as allowed only for the install."""
    from harness.gate.intake import materialize_commit
    root, sha = project
    home, new_run = run_ctx
    tree = tmp_path / "tree"
    tree.mkdir()
    materialize_commit(root, sha, tree)
    probe = RunnableCheck(CheckSpec(id="probe"),
                          'curl -s -m 8 -o /dev/null -w "%{http_code}" https://pypi.org/simple/attrs/; true')
    spec = checked_spec(install=policy.install, registries=REGISTRIES)
    with sandbox_session(adapter, sandbox_name(new_run().run_id, "probe", 1)) as handle:
        prep = prepare(adapter, handle, tree, spec)
        assert prep.install_ok
        ran = run_checks(adapter, prep.handle, [probe], workdir="/work")
        assert ran["probe"].exec.stdout_text.strip() == "403"
        log = adapter.policy_log(prep.handle)
        assert any(e.host.startswith("pypi.org") and e.allowed for e in log)       # the window worked
        assert any(e.host.startswith("pypi.org") and not e.allowed for e in log)   # and the check was blocked


def test_an_install_failure_with_an_unchanged_lockfile_is_infra(adapter, project, baseline, run_ctx):
    spec = CheckSpec(id="unit", junit="unit.xml")
    broken = Policy(Source.DECLARED, "p" * 64, checks=(PolicyCheck(spec, CHECK),),
                    install="uv sync --frozen --no-such-flag", network_registries=REGISTRIES)
    with pytest.raises(GateInfra, match="install"):
        gate(adapter, project, broken, baseline, run_ctx, lambda w: write_files(w, {"x.txt": "1"}))
