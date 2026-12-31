"""Spec: baseline-cache."""

import json
import os

import pytest

from conftest import git
from fakesbx import Behave, FakeSbx
from harness import runstore, safefs
from harness.gate.baseline import (BaselineCache, BaselineInfra, baseline_key, run_baseline)
from harness.gate.checks import (DEFAULT_BASELINE_TIMEOUT, TIMEOUT_CEILING, TIMEOUT_FLOOR, RunnableCheck,
                                 choose_timeout)
from harness.policy import Policy, Source
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import CheckSpec, RunState, TestStatus

JUNIT = (b'<testsuite><testcase classname="a" name="ok" time="0.1"/>'
         b'<testcase classname="a" name="old_fail"><failure message="bad">trace</failure></testcase></testsuite>')


def report(vm_files_path="/tmp/harness-out/unit.xml", data=JUNIT):
    return Behave(seconds=12.5, rc=1, effect=lambda vm: vm.files.__setitem__(vm_files_path, ("file", data)))


@pytest.fixture
def env(repo_factory, tmp_path):
    repo = repo_factory({"src/a.py": "x\n"})
    sha = git(repo, "rev-parse", "HEAD")
    root = tmp_path / "home"
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    spec = CheckSpec(id="unit", junit="unit.xml")
    policy = Policy(source=Source.DECLARED, sha256="p" * 64, install=None, network_registries=("pypi.org",))
    checks = [RunnableCheck(spec, "pytest")]
    cache = BaselineCache(root)

    def new_run():
        return runstore.start_run(root, "task", sha, repo)

    class E:
        pass
    e = E()
    e.repo, e.sha, e.root, e.fake, e.adapter, e.policy, e.checks, e.cache, e.new_run = (
        repo, sha, root, fake, adapter, policy, checks, cache, new_run)
    return e


def go(e, run=None, policy=None, version="sbx v0.57.0"):
    return run_baseline(e.adapter, e.repo, run or e.new_run(), policy or e.policy, e.checks, e.cache,
                        tool_versions=version)


def creates(fake):
    return [c for c in fake.calls if c[1] == "create"]


def test_baseline_records_failures_and_durations_and_cleans_up(env):
    env.fake.then(Behave(), report())                      # check-empty, the check
    run = env.new_run()
    res = go(env, run)
    out = res.outcomes["unit"]
    assert not res.from_cache and out.duration == pytest.approx(12.5)
    assert {t.id: t.status for t in out.tests} == {"a::ok": TestStatus.PASSED, "a::old_fail": TestStatus.FAILED}
    assert not env.fake.vms                                 # VM destroyed
    doc = json.loads((run.path / "baseline.json").read_text())
    assert doc["key"] == res.key and "unit" in doc["outcomes"]
    assert any(env.cache.root.glob("baselines/*.json"))
    events = [json.loads(l)["event"] for l in (run.path / "run.jsonl").read_text().splitlines()]
    assert "baseline.started" in events and "baseline.check" in events and "baseline.ended" in events


def test_same_key_is_a_cache_hit_with_no_vm(env):
    env.fake.then(Behave(), report())
    first = go(env)
    env.fake.calls.clear()
    run2 = env.new_run()
    second = go(env, run2)
    assert second.from_cache and second.outcomes == first.outcomes
    assert not creates(env.fake) and not env.fake.calls
    assert (run2.path / "baseline.json").read_text() == (env.cache.root / "baselines" / f"{first.key}.json").read_text()
    assert "baseline.cached" in (run2.path / "run.jsonl").read_text()


def test_every_key_part_causes_a_rerun(env):
    env.fake.then(Behave(), report())
    go(env)
    cases = [
        (dict(policy=Policy(Source.DECLARED, "q" * 64)), 0),                      # policy hash
        (dict(policy=Policy(Source.DECLARED, "p" * 64, install="uv sync")), 1),   # install command (+1 exec)
        (dict(version="sbx v0.60.0"), 0),                                          # tool version
    ]
    for kwargs, extra in cases:
        env.fake.calls.clear()
        env.fake.then(Behave(), *[Behave()] * extra, report())
        res = go(env, **kwargs)
        assert not res.from_cache, kwargs
        assert creates(env.fake), kwargs


def test_key_parts_all_matter():
    base = baseline_key("a" * 40, "p", "uv sync", "v1")
    for other in (baseline_key("b" * 40, "p", "uv sync", "v1"), baseline_key("a" * 40, "q", "uv sync", "v1"),
                  baseline_key("a" * 40, "p", None, "v1"), baseline_key("a" * 40, "p", "uv sync", "v2"),
                  baseline_key("a" * 40, "p", "uv sync", "v1", hidden_hash="h"),
                  baseline_key("a" * 40, "p", "uv sync", "v1", root="backend")):
        assert other.key() != base.key()
    assert baseline_key("a" * 40, "p", "uv sync", "v1").key() == base.key()


def test_corrupt_cache_entry_is_ignored_and_replaced(env):
    env.fake.then(Behave(), report())
    first = go(env)
    path = env.cache.root / "baselines" / f"{first.key}.json"
    path.write_text('{"format": 1, "key": "' + first.key + '", "outcomes": {"unit": {')   # truncated
    env.fake.then(Behave(), report())
    again = go(env)
    assert not again.from_cache
    assert json.loads(path.read_text())["key"] == first.key          # replaced by a valid entry


def test_entry_with_the_wrong_key_or_checks_is_not_used(env):
    env.fake.then(Behave(), report())
    first = go(env)
    path = env.cache.root / "baselines" / f"{first.key}.json"
    doc = json.loads(path.read_text())
    doc["key"] = "0" * 64
    path.write_text(json.dumps(doc))
    env.fake.then(Behave(), report())
    assert not go(env).from_cache


def test_symlinked_cache_location_is_refused(env, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env.cache.root.mkdir(parents=True)
    os.symlink(elsewhere, env.cache.root / "baselines")
    env.fake.then(Behave(), report())
    with pytest.raises(safefs.UnsafePathError):
        go(env)
    assert list(elsewhere.iterdir()) == []


def test_no_leftover_temp_files_in_the_cache(env):
    env.fake.then(Behave(), report())
    go(env)
    assert [p.name for p in (env.cache.root / "baselines").iterdir() if p.name.endswith(".tmp")] == []


# -- never cached --------------------------------------------------------------------

def assert_not_cached(env):
    assert not list(env.cache.root.glob("baselines/*.json")) and not env.fake.vms


def test_missing_report_is_infra_and_not_cached(env):
    env.fake.then(Behave(), Behave(rc=0))                    # check ran, wrote no junit
    with pytest.raises(BaselineInfra, match="JUnit"):
        go(env)
    assert_not_cached(env)


def test_unparseable_report_is_infra_and_not_cached(env):
    env.fake.then(Behave(), report(data=b"<not xml"))
    with pytest.raises(BaselineInfra):
        go(env)
    assert_not_cached(env)


def test_failed_install_is_infra_with_the_log_tail_and_not_cached(env):
    policy = Policy(Source.DECLARED, "p" * 64, install="uv sync --frozen", network_registries=("pypi.org",))
    env.fake.then(Behave(), Behave(rc=1, err=b"ssh: Could not resolve hostname github.com"))
    with pytest.raises(BaselineInfra, match="github.com"):
        go(env, policy=policy)
    assert_not_cached(env)


def test_dead_vm_is_infra_and_not_cached(env):
    env.fake.then(Behave(), Behave(effect=lambda vm: vm.restart()))
    with pytest.raises(BaselineInfra):
        go(env)
    assert_not_cached(env)


def test_a_timed_out_check_is_not_a_baseline(env):
    env.fake.then(Behave(), Behave(hang=True))
    with pytest.raises(BaselineInfra, match="timed out"):
        go(env)
    assert_not_cached(env)


# -- timeouts ------------------------------------------------------------------------

@pytest.mark.parametrize("duration,expected", [(None, DEFAULT_BASELINE_TIMEOUT), (1.0, TIMEOUT_FLOOR),
                                                (60.0, 180.0), (5000.0, TIMEOUT_CEILING)])
def test_timeout_is_a_bounded_multiple_of_the_baseline(duration, expected):
    assert choose_timeout(duration) == expected


def test_tool_version_reads_the_sbx_version_line():
    fake = FakeSbx()
    assert SbxAdapter(fake).tool_version().startswith("sbx version v0.57.0")
    fake.version_rc = 1
    assert SbxAdapter(fake).tool_version() == ""
