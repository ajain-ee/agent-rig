from pathlib import Path

from harness.parsers.coverage import parse_cobertura
from harness.parsers.junit import parse_junit
from harness.verdict.types import Coverage, TestStatus, Unparseable

FIX = Path(__file__).parent / "fixtures" / "pytest"


def by_id(results):
    return {r.id: r for r in results}


def test_real_pytest_statuses():
    r = by_id(parse_junit((FIX / "basic.xml").read_bytes()))
    assert r["test_basic::test_pass"].status == TestStatus.PASSED
    assert r["test_basic::test_fail"].status == TestStatus.FAILED
    assert r["test_basic::test_error"].status == TestStatus.ERROR
    assert r["test_basic::test_skip"].status == TestStatus.SKIPPED
    assert r["test_basic::test_xfail"].status == TestStatus.XFAIL
    assert r["test_basic::test_xpass"].status == TestStatus.PASSED  # pytest does not mark xpass
    assert r["test_basic::test_xpass_strict"].status == TestStatus.FAILED
    assert r["test_basic::test_param[1-2]"].status == TestStatus.PASSED
    assert "assert 3 == 4" in r["test_basic::test_fail"].message


def test_collection_error_has_empty_classname():
    r = parse_junit((FIX / "collection_error.xml").read_bytes())
    assert [(t.id, t.status) for t in r] == [("test_broken", TestStatus.ERROR)]


def test_zero_testcases():
    assert parse_junit((FIX / "empty.xml").read_bytes()) == ()


def test_nested_suites():
    xml = b"""<testsuites><testsuite name="a"><testsuite name="b">
      <testcase classname="x" name="t1"/></testsuite>
      <testcase classname="x" name="t2"><failure message="m"/></testcase></testsuite></testsuites>"""
    r = by_id(parse_junit(xml))
    assert set(r) == {"x::t1", "x::t2"}
    assert r["x::t2"].status == TestStatus.FAILED


def test_testsuite_root():
    r = parse_junit(b'<testsuite><testcase classname="c" name="n"/></testsuite>')
    assert [t.id for t in r] == ["c::n"]


def test_duplicate_ids_failure_wins_either_order():
    ok = '<testcase classname="c" name="n"/>'
    bad = '<testcase classname="c" name="n"><failure message="x"/></testcase>'
    for body in (ok + bad, bad + ok):
        r = parse_junit(f"<testsuite>{body}</testsuite>".encode())
        assert [(t.id, t.status) for t in r] == [("c::n", TestStatus.FAILED)]


def test_count_attribute_is_ignored():
    xml = b'<testsuite tests="999" failures="0"><testcase classname="c" name="n"><failure/></testcase></testsuite>'
    r = parse_junit(xml)
    assert len(r) == 1 and r[0].status == TestStatus.FAILED


def test_entity_bomb_is_unparseable():
    bomb = b"""<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>
    <testsuite><testcase classname="c" name="&b;"/></testsuite>"""
    r = parse_junit(bomb, "bomb.xml")
    assert isinstance(r, Unparseable) and r.file == "bomb.xml"


def test_external_entity_is_unparseable():
    xxe = b"""<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>
    <testsuite><testcase classname="c" name="&e;"/></testsuite>"""
    assert isinstance(parse_junit(xxe), Unparseable)


def test_oversized_is_unparseable():
    r = parse_junit(b"<testsuite>" + b" " * 100 + b"</testsuite>", "big.xml", max_bytes=50)
    assert isinstance(r, Unparseable) and "size cap" in r.reason


def test_truncated_xml_names_file():
    r = parse_junit(b'<testsuite><testcase classname="c" name="n"', "unit.xml")
    assert isinstance(r, Unparseable) and r.file == "unit.xml"


def test_wrong_root_and_garbage_do_not_raise():
    assert isinstance(parse_junit(b"<html/>"), Unparseable)
    assert isinstance(parse_junit(b"\xff\xfe not xml"), Unparseable)
    assert isinstance(parse_junit(b""), Unparseable)


def test_cobertura_real():
    cov = parse_cobertura((FIX / "cov.xml").read_bytes())
    assert isinstance(cov, Coverage)
    (f,) = cov.files
    assert f.path == "mod.py"
    assert f.covered_lines == (1, 2, 4)
    assert f.uncovered_lines == (5, 6, 7)
    assert f.line_rate == 0.5


def test_cobertura_ignores_claimed_rate_and_merges_duplicate_classes():
    xml = b"""<coverage line-rate="1.0"><packages><package><classes>
      <class filename="a.py" line-rate="1.0"><lines><line number="1" hits="0"/><line number="2" hits="1"/></lines></class>
      <class filename="a.py"><lines><line number="1" hits="3"/></lines></class>
    </classes></package></packages></coverage>"""
    (f,) = parse_cobertura(xml).files
    assert f.covered_lines == (1, 2) and f.line_rate == 1.0


def test_cobertura_hostile():
    assert isinstance(parse_cobertura(b"<coverage><class filename='a'><line number='x' hits='1'/></class></coverage>"), Unparseable)
    assert isinstance(parse_cobertura(b"<nope/>"), Unparseable)
    assert isinstance(parse_cobertura(b"<coverage"), Unparseable)
