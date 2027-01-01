"""Real `sbx`: the host catalog (spec host-catalog). Opt in: HARNESS_SBX_TESTS=1. VMs are removed after each test."""

import secrets

import pytest

from conftest import git, make_repo
from hostcat import approve
from harness import orchestrate, runstore
from harness.policy import load_policy
from harness.sandbox import sandbox_session
from harness.sandbox.sbx import SbxAdapter, SubprocessRunner

pytestmark = pytest.mark.sbx


@pytest.fixture(scope="module")
def adapter():
    return SbxAdapter(SubprocessRunner())


@pytest.fixture(autouse=True)
def no_vm_left(adapter):
    before = set(adapter.list_names("harness-"))
    yield
    left = set(adapter.list_names("harness-")) - before
    for n in left:
        adapter.destroy(n)
    assert not left, sorted(left)


def test_a_host_in_neither_the_policy_nor_the_catalog_is_blocked_while_a_window_is_open(adapter):
    name = f"harness-itest-{secrets.token_hex(4)}-cat"
    with sandbox_session(adapter, name, network_allow=["pypi.org"]) as handle:
        assert adapter.reachable(handle, "pypi.org") is True
        assert adapter.reachable(handle, "example.org") is False
        assert any(e.host.startswith("example.org") and not e.allowed for e in adapter.policy_log(handle))


def test_an_unapproved_policy_host_ends_host_not_approved_and_no_vm_is_created(adapter, tmp_path):
    repo = make_repo(tmp_path / "repo", {
        ".harness.yaml": "checks: [{id: unit, run: 'true'}]\ninstall: 'true'\nnetwork: {registries: [pypi.org, example.org]}\n"})
    sha = git(repo, "rev-parse", "HEAD")
    home = tmp_path / "home"
    approve(home, "pypi.org")
    run = runstore.start_run(home, "task", sha, repo)
    policy = load_policy(repo, sha).policy
    calls = []

    class Spy(SubprocessRunner):
        def run(self, argv, **kw):
            calls.append(list(argv))
            return super().run(argv, **kw)
    out = orchestrate.execute(run, policy, "task", (), repo, home, adapter=SbxAdapter(Spy()))
    assert (out.outcome, out.reason) == ("escalate", "host-not-approved") and "example.org" in out.detail
    assert not [c for c in calls if "create" in c[:3] or ("policy" in c and "allow" in c)]
