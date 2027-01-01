"""A Gatehouse-shaped run on a clone of a real repo (task 8.4). Opt in with HARNESS_SBX_TESTS=1 and
HARNESS_GATEHOUSE_REPO=<path to a git checkout>; add HARNESS_GATEHOUSE_FULL=1 for its 4-5 minute integration suite.

The checkout is only read: the test makes its own ``git clone`` of the committed HEAD under a temp dir.
Shape being proven: nested ``root``, private dependencies installed from vendored wheels, a Docker image
pulled in the install window, checks run closed, and a patch that replaces a vendored wheel is restored.
"""

import os
import subprocess

import pytest

from conftest import _ENV, git, make_patch
from hostcat import approve
from harness import runstore
from harness.gate.baseline import BaselineCache, run_baseline
from harness.gate.gate import run_gate, runnable_checks
from harness.policy import Policy, PolicyCheck, Source
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner
from harness.verdict.types import CheckSpec, GateStatus

pytestmark = [pytest.mark.sbx, pytest.mark.skipif(not os.environ.get("HARNESS_GATEHOUSE_REPO"),
                                                  reason="set HARNESS_GATEHOUSE_REPO to a gatehouse checkout")]

HOSTS = ("pypi.org", "files.pythonhosted.org", "registry-1.docker.io", "auth.docker.io",
         "production.cloudflare.docker.com", "production.cloudfront.docker.com")
INSTALL = ("uv sync --frozen --no-install-package mcp-control-core --no-install-package mcp-adapter-truefoundry"
           " && uv pip install --python .venv/bin/python --no-deps ./vendor/*.whl"
           " && docker pull postgres:16 && docker pull testcontainers/ryuk:0.8.1")


def checks():
    out = [PolicyCheck(CheckSpec(id="unit", junit="unit.xml"),
                       '.venv/bin/pytest tests/unit -q --junitxml="$HARNESS_OUT/unit.xml"')]
    if os.environ.get("HARNESS_GATEHOUSE_FULL") == "1":
        out.append(PolicyCheck(CheckSpec(id="integration", junit="int.xml"),
                               '.venv/bin/pytest tests/integration -q --junitxml="$HARNESS_OUT/int.xml"'))
    return tuple(out)


def test_gatehouse_baseline_and_a_gate_with_a_replaced_vendored_wheel(tmp_path):
    adapter = SbxAdapter(SubprocessRunner())
    before = set(adapter.list_names("harness-"))
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", os.environ["HARNESS_GATEHOUSE_REPO"], str(clone)],
                   check=True, env=_ENV)
    sha = git(clone, "rev-parse", "HEAD")
    home = tmp_path / "home"
    approve(home, *HOSTS)
    policy = Policy(Source.DECLARED, "g" * 64, checks=checks(), install=INSTALL, root="backend",
                    network_registries=HOSTS)
    new_run = lambda: runstore.start_run(home, "task", sha, clone)

    base = run_baseline(adapter, clone, new_run(), policy, runnable_checks(policy), BaselineCache(home),
                        tool_versions=adapter.tool_version())
    unit = base.outcomes["unit"]
    assert unit.exit_code == 0 and unit.tests and len(unit.tests) > 500

    wheel = next(p for p in git(clone, "ls-files", "backend/vendor").splitlines() if p.endswith(".whl"))

    def edit(w):
        (w / wheel).write_bytes(b"NOT A WHEEL")                       # hostile: replace a vendored wheel
        src = next((w / "backend/src/gatehouse").glob("*.py"))
        src.write_text(src.read_text() + "\n# harmless change\n")

    patch = make_patch(tmp_path, clone, sha, edit)
    g = run_gate(adapter, clone, new_run(), policy, base.outcomes, patch, 1, scanner=None)
    assert wheel in g.intake.restored
    assert g.result.status is GateStatus.GREEN, g.result
    assert set(adapter.list_names("harness-")) == before
