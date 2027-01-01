"""Spec: baseline-cache."""

import json
import os

import pytest

from conftest import git
from fakesbx import Behave, FakeSbx
from hostcat import approve, open_gate
from harness import runstore, safefs
from harness.gate.baseline import (BaselineCache, BaselineInfra, baseline_key, run_baseline)
from harness.gate.checks import (DEFAULT_BASELINE_TIMEOUT, TIMEOUT_CEILING, TIMEOUT_FLOOR, RunnableCheck,
                                 choose_timeout)
from harness.policy import Policy, Source
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import CheckSpec, RunState, Stability, TestStatus

JUNIT = (b'<testsuite><testcase classname="a" name="ok" time="0.1"/>'
         b'<testcase classname="a" name="old_fail"><failure message="bad">trace</failure></testcase></testsuite>')


def probe(n=2, **kw):
    """n probe runs, each: the VM's preparation, then the check."""
    out = []
    for _ in range(n):
        out += [Behave(), report(**kw)]
    return out


def report(vm_files_path="/tmp/harness-out/unit.xml", data=JUNIT):
    return Behave(seconds=12.5, rc=1, effect=lambda vm: vm.files.__setitem__(vm_files_path, ("file", data)))


@pytest.fixture
def env(repo_factory, tmp_path):
    repo = repo_factory({"src/a.py": "x\n"})
    sha = git(repo, "rev-parse", "HEAD")
    root = tmp_path / "home"
    approve(root)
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
    env.fake.then(*probe())                      # check-empty, the check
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
    env.fake.then(*probe())
    first = go(env)
    env.fake.calls.clear()
    run2 = env.new_run()
    second = go(env, run2)
    assert second.from_cache and second.outcomes == first.outcomes
    assert not creates(env.fake) and not env.fake.calls
    assert (run2.path / "baseline.json").read_text() == (env.cache.root / "baselines" / f"{first.key}.json").read_text()
    assert "baseline.cached" in (run2.path / "run.jsonl").read_text()


def test_every_key_part_causes_a_rerun(env):
    env.fake.then(*probe())
    go(env)
    cases = [
        (dict(policy=Policy(Source.DECLARED, "q" * 64)), 0),                      # policy hash
        (dict(policy=Policy(Source.DECLARED, "p" * 64, install="uv sync")), 1),   # install command (+1 exec)
        (dict(version="sbx v0.60.0"), 0),                                          # tool version
    ]
    for kwargs, extra in cases:
        env.fake.calls.clear()
        env.fake.then(*([Behave(), *[Behave()] * extra, report()] * 2))
        res = go(env, **kwargs)
        assert not res.from_cache, kwargs
        assert creates(env.fake), kwargs


def test_key_parts_all_matter():
    base = baseline_key("a" * 40, "p", "uv sync", "v1")
    for other in (baseline_key("b" * 40, "p", "uv sync", "v1"), baseline_key("a" * 40, "q", "uv sync", "v1"),
                  baseline_key("a" * 40, "p", None, "v1"), baseline_key("a" * 40, "p", "uv sync", "v2"),
                  baseline_key("a" * 40, "p", "uv sync", "v1", hidden_hash="h"),
                  baseline_key("a" * 40, "p", "uv sync", "v1", root="backend"),
                  baseline_key("a" * 40, "p", "uv sync", "v1", stability='{"unit":[2,4,0.2]}')):
        assert other.key() != base.key()
    assert baseline_key("a" * 40, "p", "uv sync", "v1").key() == base.key()


def test_corrupt_cache_entry_is_ignored_and_replaced(env):
    env.fake.then(*probe())
    first = go(env)
    path = env.cache.root / "baselines" / f"{first.key}.json"
    path.write_text('{"format": 1, "key": "' + first.key + '", "outcomes": {"unit": {')   # truncated
    env.fake.then(*probe())
    again = go(env)
    assert not again.from_cache
    assert json.loads(path.read_text())["key"] == first.key          # replaced by a valid entry


def test_entry_with_the_wrong_key_or_checks_is_not_used(env):
    env.fake.then(*probe())
    first = go(env)
    path = env.cache.root / "baselines" / f"{first.key}.json"
    doc = json.loads(path.read_text())
    doc["key"] = "0" * 64
    path.write_text(json.dumps(doc))
    env.fake.then(*probe())
    assert not go(env).from_cache


def test_symlinked_cache_location_is_refused(env, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env.cache.root.mkdir(parents=True, exist_ok=True)
    os.symlink(elsewhere, env.cache.root / "baselines")
    env.fake.then(*probe())
    with pytest.raises(safefs.UnsafePathError):
        go(env)
    assert list(elsewhere.iterdir()) == []


def test_no_leftover_temp_files_in_the_cache(env):
    env.fake.then(*probe())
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


# -- S11: the adaptive probe ---------------------------------------------------------

def varied(n):
    """A report whose ids differ between runs: ``a::ok`` plus one id that changes each time."""
    body = (b'<testsuite><testcase classname="a" name="ok"/><testcase classname="a" name="v%d"/></testsuite>' % n)
    return Behave(seconds=2.0 + n, effect=lambda vm: vm.files.__setitem__("/tmp/harness-out/unit.xml", ("file", body)))


def test_a_steady_check_stops_at_two_runs_and_stores_the_stable_set(env):
    env.fake.then(*probe(2))
    res = go(env)
    out = res.outcomes["unit"]
    assert out.runs == 2 and not out.unstable
    assert {t.id for t in out.tests} == {"a::ok", "a::old_fail"}
    assert len(creates(env.fake)) == 2 and not env.fake.vms                 # a fresh VM per run, both destroyed


def test_disagreement_triggers_a_third_run_and_records_the_unstable_ids(env):
    big = b"<testsuite>" + b"".join(b'<testcase classname="s" name="t%d"/>' % i for i in range(30)) + b"%s</testsuite>"

    def run_n(n):
        body = big % (b'<testcase classname="a" name="v%d"/>' % n)
        return Behave(seconds=1.0 * n, effect=lambda vm: vm.files.__setitem__("/tmp/harness-out/unit.xml", ("file", body)))
    env.fake.then(Behave(), run_n(1), Behave(), run_n(2), Behave(), run_n(3))
    res = go(env)
    out = res.outcomes["unit"]
    assert out.runs == 3 and {u.id for u in out.unstable} == {"a::v1", "a::v2", "a::v3"}
    assert out.duration == pytest.approx(3.0)                                # the longest run
    assert len(creates(env.fake)) == 3


def test_the_cap_is_respected(env):
    spec = CheckSpec(id="unit", junit="unit.xml", stability=Stability(max_runs=2))
    env.checks = [RunnableCheck(spec, "pytest")]
    big = b"<testsuite>" + b"".join(b'<testcase classname="s" name="t%d"/>' % i for i in range(40)) + b"%s</testsuite>"
    mk = lambda n: Behave(effect=lambda vm: vm.files.__setitem__(
        "/tmp/harness-out/unit.xml", ("file", big % (b'<testcase classname="a" name="v%d"/>' % n))))
    env.fake.then(Behave(), mk(1), Behave(), mk(2), Behave(), mk(3))
    res = go(env)
    assert res.outcomes["unit"].runs == 2 and len(creates(env.fake)) == 2


def test_an_unstable_check_escalates_and_writes_no_cache_entry(env):
    from harness.gate.baseline import BaselineUnstable
    env.fake.then(Behave(), varied(1), Behave(), varied(2), Behave(), varied(3))
    with pytest.raises(BaselineUnstable, match="unit"):
        go(env)
    assert not list(env.cache.root.glob("baselines/*.json")) and not env.fake.vms


def test_a_threshold_override_lets_it_through(env):
    env.checks = [RunnableCheck(CheckSpec(id="unit", junit="unit.xml", stability=Stability(unstable_threshold=0.9)), "pytest")]
    env.fake.then(Behave(), varied(1), Behave(), varied(2), Behave(), varied(3))
    assert go(env).outcomes["unit"].unstable


def test_an_exit_only_check_runs_once(env):
    env.checks = [RunnableCheck(CheckSpec(id="lint"), "ruff .")]
    env.fake.then(Behave(), Behave())
    res = go(env)
    assert res.outcomes["lint"].runs == 1 and len(creates(env.fake)) == 1


def test_the_cache_key_changes_with_the_stability_settings(env):
    env.fake.then(*probe(2))
    go(env)
    env.checks = [RunnableCheck(CheckSpec(id="unit", junit="unit.xml", stability=Stability(max_runs=4)), "pytest")]
    env.fake.calls.clear()
    env.fake.then(*probe(2))
    assert not go(env).from_cache and creates(env.fake)


def test_an_entry_from_an_older_format_is_ignored(env):
    env.fake.then(*probe(2))
    first = go(env)
    path = env.cache.root / "baselines" / f"{first.key}.json"
    doc = json.loads(path.read_text())
    doc["format"] = 1
    path.write_text(json.dumps(doc))
    env.fake.then(*probe(2))
    assert not go(env).from_cache


def test_the_cache_round_trips_the_stable_set_and_unstable_ids(env):
    env.fake.then(Behave(), varied(1), Behave(), varied(2), Behave(), varied(3))
    env.checks = [RunnableCheck(CheckSpec(id="unit", junit="unit.xml", stability=Stability(unstable_threshold=0.9)), "pytest")]
    first = go(env)
    again = go(env)
    assert again.from_cache and again.outcomes == first.outcomes
