"""Spec: writer-session, writer network and dependency install (fake `sbx`)."""

import pytest

from fakeinj import FakeInjector
from fakesbx import Behave, FakeSbx
from hostcat import approve, open_gate
from harness import runstore
from harness.injector import InjectorUnreachable
from harness.policy import Policy, Source
from harness.sandbox import SandboxError
from harness.sandbox.sbx import SbxAdapter
from harness.writer.vm import WriterSetupError, writer_vm

from conftest import make_repo

REG = ("pypi.org", "files.pythonhosted.org")


@pytest.fixture
def env(tmp_path):
    repo = make_repo(tmp_path / "repo", {"a.txt": "x\n", ".gitignore": ".venv/\n"})
    import subprocess
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"]).decode().strip()
    approve(tmp_path / "home")
    run = runstore.start_run(tmp_path / "home", "task", sha, repo)
    fake = FakeSbx()
    return repo, run, fake, SbxAdapter(fake, clock=fake.clock)


def policy(**kw):
    return Policy(Source.DECLARED, "p" * 64, checks=(), **kw)


def test_only_the_injector_rule_and_the_claude_image(env):
    repo, run, fake, adapter = env
    inj = FakeInjector()
    with writer_vm(adapter, run, policy(), inj, repo) as w:
        vm = fake.vms[w.handle.name]
        assert vm.agent == "claude" and w.handle.name.endswith("-writer")
        assert vm.allows == [inj.network_rule]
        assert fake.commands("policy") and all(c[-1] == inj.network_rule for c in fake.commands("policy") if c[2] == "allow")
        assert len(w.baseline_sha) == 40 and w.workdir == "/work"


def test_no_install_means_no_registry_rule_and_one_probe(env):
    repo, run, fake, adapter = env
    inj = FakeInjector()
    with writer_vm(adapter, run, policy(), inj, repo) as w:
        assert not any(r in fake.vms[w.handle.name].allows for r in REG)
    assert len(inj.probes) == 1


def test_install_window_then_injector_probe_on_the_restarted_vm(env):
    repo, run, fake, adapter = env
    inj = FakeInjector()
    fake.then(Behave(), Behave())          # the empty-directory check, then the install
    with writer_vm(adapter, run, policy(install="uv sync --frozen", network_registries=REG), inj, repo) as w:
        vm = fake.vms[w.handle.name]
        assert vm.allows == [inj.network_rule]          # registries revoked, injector rule kept
        assert inj.probes == [vm.boot_id] and w.handle.boot_id == vm.boot_id    # probed after the restart
        assert "stop" in [c[1] for c in fake.calls]


def test_a_failed_install_stops_before_the_writer_and_destroys_the_vm(env):
    repo, run, fake, adapter = env
    fake.then(Behave(), Behave(rc=1, err=b"no such package"))
    inj = FakeInjector()
    with pytest.raises(WriterSetupError, match="install failed"):
        with writer_vm(adapter, run, policy(install="uv sync", network_registries=REG), inj, repo):
            pytest.fail("the body must not run")
    assert fake.vms == {} and inj.probes == []


def test_injector_unreachable_propagates_and_the_vm_is_destroyed(env):
    repo, run, fake, adapter = env
    with pytest.raises(InjectorUnreachable):
        with writer_vm(adapter, run, policy(), FakeInjector(fail_probe=True), repo):
            pytest.fail("the body must not run")
    assert fake.vms == {}


def test_a_body_error_is_not_converted_and_the_vm_is_destroyed(env):
    repo, run, fake, adapter = env
    with pytest.raises(KeyError):
        with writer_vm(adapter, run, policy(), FakeInjector(), repo):
            raise KeyError("loop bug")
    assert fake.vms == {}


def test_unknown_base_is_a_setup_error(env):
    repo, run, fake, adapter = env
    run.base_sha = "0" * 40
    with pytest.raises(WriterSetupError, match="cannot build"):
        with writer_vm(adapter, run, policy(), FakeInjector(), repo):
            pytest.fail("the body must not run")
    assert fake.vms == {}
    assert issubclass(WriterSetupError, SandboxError)
