"""A recipe with window inputs on a real `sbx` (spec: recipe-contract, window-inputs, environment-fingerprint).

Opt in: HARNESS_SBX_TESTS=1. Needs network for the install window (PyPI).
"""

import pytest

from conftest import commit_all, git, make_repo
from hostcat import approve, open_gate
from harness import recipe as recipe_mod
from harness.gate.intake import materialize_commit
from harness.gate.prepare import prepare
from harness.policy import Policy, Recipe, Source
from harness.sandbox import sandbox_name, sandbox_session
from harness.verdict.types import RunState
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner

pytestmark = pytest.mark.sbx

SCRIPT = """#!/bin/sh
set -e
ls -A > "$HOME/.seen-in-window"
uv venv .venv -q
uv pip install -q --python .venv/bin/python -r requirements.txt
"""


@pytest.fixture(scope="module")
def adapter():
    return SbxAdapter(SubprocessRunner())


def read(adapter, handle, command):
    res = adapter.exec(handle, ["sh", "-c", command], timeout=60)
    assert res.run_state is RunState.EXITED and res.exit_code == 0, res
    return res.stdout_text.strip()


def test_only_the_declared_inputs_are_present_during_the_window_and_the_rest_arrives_after(adapter, tmp_path):
    before = set(adapter.list_names("harness-"))
    repo = make_repo(tmp_path / "repo", {
        "requirements.txt": "six==1.16.0\n", "src.py": "print('source')\n", ".harness/setup.sh": SCRIPT})
    sha = git(repo, "rev-parse", "HEAD")
    policy = Policy(Source.DECLARED, "p" * 64, network_registries=("pypi.org", "files.pythonhosted.org"),
                    recipe=Recipe(".harness/setup.sh", ("requirements.txt",), ("uv --version",)))
    spec = recipe_mod.build_spec(policy, repo, sha, hosts=open_gate(tmp_path / "home"))
    tree = tmp_path / "tree"
    tree.mkdir()
    materialize_commit(repo, sha, tree)
    with sandbox_session(adapter, sandbox_name("20270101T000000Z-recipe01", "recipe", 1)) as handle:
        prep = prepare(adapter, handle, tree, spec)
        assert prep.install_ok, prep.install and prep.install.stderr_text
        assert read(adapter, prep.handle, "cat $HOME/.seen-in-window") == "requirements.txt"     # nothing else yet
        assert read(adapter, prep.handle, "cat /work/src.py") == "print('source')"               # after the window
        assert read(adapter, prep.handle, "cd /work && .venv/bin/python -c 'import six; print(six.__version__)'"
                    ) == "1.16.0"                                                                  # the recipe's files survive
        assert read(adapter, prep.handle, "stat -c %U /work/src.py /work/.venv") == "agent\nagent"
        assert prep.image_identity and prep.image_identity.startswith("sha256:")
        (probe,) = prep.fingerprint.probes
        assert probe.exit_code == 0 and probe.output.startswith("uv ")
        assert prep.log_mark is not None
    assert set(adapter.list_names("harness-")) == before
