"""Spec: baseline-stability (pure logic over real captured reports)."""

from pathlib import Path

from harness.parsers.junit import parse_junit, parse_junit_files
from harness.verdict.stability import needs_more_runs, runs_agree, stable_set, top_flippers, unstable_reason
from harness.verdict.types import Stability, TestResult, TestStatus

FIX = Path(__file__).parent / "fixtures"
P, F = TestStatus.PASSED, TestStatus.FAILED


def go(name):
    return parse_junit((FIX / "go" / f"{name}.xml").read_bytes())


def maven(run):
    files = sorted((FIX / "maven" / run).glob("*.xml"))
    return parse_junit_files([(f.name, f.read_bytes()) for f in files])


def synth(n, status=P):
    return tuple(TestResult(f"t{i}", status) for i in range(n))


def test_the_random_tempdir_id_is_unstable():
    ss = stable_set([go("base1"), go("base2"), go("base3")])
    names = [u.id for u in ss.unstable]
    assert any("TestFileMatcherRootRelative//tmp/" in n for n in names)
    assert all(not t.id.startswith("github.com/caddyserver/caddy/v2/modules/caddyhttp/fileserver::TestFileMatcherRootRelative//tmp") for t in ss.stable)


def test_flipping_status_is_unstable_and_a_steady_failure_is_stable():
    a = (TestResult("x", P), TestResult("y", F), TestResult("z", P))
    b = (TestResult("x", F), TestResult("y", F), TestResult("z", P))
    ss = stable_set([a, b])
    assert [u.id for u in ss.unstable] == ["x"] and ss.unstable[0].seen == ("passed", "failed")
    assert {t.id: t.status for t in ss.stable} == {"y": F, "z": P}


def test_a_changed_instance_count_is_unstable():
    a = (TestResult("x", P, count=2),)
    b = (TestResult("x", P, count=1),)
    assert [u.id for u in stable_set([a, b]).unstable] == ["x"]


def test_volatile_id_records_absent():
    ss = stable_set([(TestResult("a", P), TestResult("v1", P)), (TestResult("a", P), TestResult("v2", P))])
    assert {u.id: u.seen for u in ss.unstable} == {"v1": ("passed", "absent"), "v2": ("absent", "passed")}
    assert ss.total == 3 and abs(ss.share - 2 / 3) < 1e-9


def test_a_steady_check_stops_at_two_runs():
    r1, r2 = maven("run1"), maven("run2")
    assert runs_agree(r1, r2)
    assert needs_more_runs([r1], Stability())                        # one run: go on
    assert not needs_more_runs([r1, r2], Stability())


def test_a_flaky_check_goes_to_a_third_run_and_stops_at_the_cap():
    r1, r2, r3 = go("base1"), go("base2"), go("base3")
    assert not runs_agree(r1, r2)
    assert needs_more_runs([r1, r2], Stability(max_runs=3))
    assert not needs_more_runs([r1, r2, r3], Stability(max_runs=3))


def test_min_runs_forces_a_third_run_even_when_two_agree():
    r1, r2 = maven("run1"), maven("run2")
    assert needs_more_runs([r1, r2], Stability(min_runs=3, max_runs=4))


def test_a_run_that_teaches_nothing_new_stops_the_probe():
    a, b, c = synth(10), synth(10)[:9], synth(10)[:9]
    # run 3 (c) agrees with run 2, so the probe stops even with room left
    assert not needs_more_runs([a, b, c], Stability(max_runs=5))
    d = (*synth(10)[:8], TestResult("t9", F))
    e = (*synth(10)[:7], TestResult("t8", F), TestResult("t9", P))
    assert needs_more_runs([a, b], Stability(max_runs=5))
    assert needs_more_runs([a, b, d], Stability(max_runs=5))
    assert not needs_more_runs([a, b, d, e], Stability(max_runs=4))


def test_sixty_percent_unstable_escalates_and_ten_does_not():
    base = synth(100)
    flip = lambda n: tuple(TestResult(t.id, F if int(t.id[1:]) < n else P) for t in base)
    sixty, ten = stable_set([base, flip(60)]), stable_set([base, flip(10)])
    text = unstable_reason("unit", sixty.share, sixty.unstable, sixty.total, 0.20)
    assert text and "unit" in text and "60 of 100" in text
    assert unstable_reason("unit", ten.share, ten.unstable, ten.total, 0.20) is None
    assert unstable_reason("unit", 0.4, sixty.unstable[:40], 100, 0.5) is None        # threshold override


def test_the_escalation_names_the_most_flipping_tests():
    a, b, c = (TestResult("a", P), TestResult("b", P)), (TestResult("a", F), TestResult("b", P)), (TestResult("a", P), TestResult("b", F))
    ss = stable_set([a, b, c])
    assert top_flippers(ss.unstable)[0].id == "a" and top_flippers(ss.unstable)[0].flips == 2


def test_no_runs_is_empty():
    ss = stable_set([])
    assert ss.share == 0.0 and not ss.stable
