"""Spec: gate-run and check-integrity (report hygiene, several report files), with the fake adapter."""

import pytest

from fakesbx import Behave, FakeSbx
from harness.gate.checks import (CLEAR_FAILED, MAX_REPORT_FILES, RunnableCheck, check_script, clear_commands,
                                 run_checks)
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import CheckSpec, TestStatus

WORK = "/work"
PAT = ("target/surefire-reports/TEST-*.xml",)


def case(name, ok=True):
    body = "" if ok else "<failure message='x'/>"
    return f'<testsuite><testcase classname="C" name="{name}">{body}</testcase></testsuite>'.encode()


@pytest.fixture
def vm():
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create("harness-t", agent="shell")
    return fake, adapter, handle


def place(fake, *names, data=None):
    for i, n in enumerate(names):
        fake.vms["harness-t"].files[f"{WORK}/target/surefire-reports/{n}"] = ("file", data or case(f"t{i}"))


def listing(*names):
    return Behave(out=b"".join(f"./target/surefire-reports/{n}".encode() + b"\0" for n in names))


def run(adapter, handle, spec, command="mvn test"):
    return run_checks(adapter, handle, [RunnableCheck(spec, command)], workdir=WORK)["unit"]


def test_several_report_files_are_merged(vm):
    fake, adapter, handle = vm
    names = [f"TEST-c{i}.xml" for i in range(5)]
    place(fake, *names)
    fake.then(Behave(), listing(*names))
    got = run(adapter, handle, CheckSpec("unit", junit=PAT))
    assert got.outcome.report_error is None and len(got.outcome.tests) == 5
    assert not got.outcome.report_missing


def test_the_same_id_in_two_files_counts_twice(vm):
    fake, adapter, handle = vm
    place(fake, "TEST-a.xml", "TEST-b.xml", data=case("same", ok=True))
    fake.vms["harness-t"].files[f"{WORK}/target/surefire-reports/TEST-b.xml"] = ("file", case("same", ok=False))
    fake.then(Behave(rc=1), listing("TEST-a.xml", "TEST-b.xml"))
    (t,) = run(adapter, handle, CheckSpec("unit", junit=PAT)).outcome.tests
    assert (t.count, t.failed_count, t.status) == (2, 1, TestStatus.FAILED)


def test_no_matching_file_is_a_missing_report(vm):
    fake, adapter, handle = vm
    fake.then(Behave(rc=1), Behave())
    out = run(adapter, handle, CheckSpec("unit", junit=PAT)).outcome
    assert out.report_missing and out.tests is None


def test_one_malformed_file_makes_the_check_report_unparseable(vm):
    fake, adapter, handle = vm
    place(fake, "TEST-a.xml")
    place(fake, "TEST-b.xml", data=b"<testsuite")
    fake.then(Behave(), listing("TEST-a.xml", "TEST-b.xml"))
    out = run(adapter, handle, CheckSpec("unit", junit=PAT)).outcome
    assert out.tests is None and "unparseable" in out.report_error and not out.report_missing


def test_more_than_the_file_cap_is_misconfigured(vm):
    fake, adapter, handle = vm
    names = [f"TEST-{i}.xml" for i in range(MAX_REPORT_FILES + 1)]
    fake.then(Behave(), listing(*names))
    out = run(adapter, handle, CheckSpec("unit", junit=PAT)).outcome
    assert out.tests is None and "1000" in out.report_error and not out.report_missing


def test_a_file_that_cannot_be_copied_is_misconfigured_not_silently_dropped(vm):
    fake, adapter, handle = vm
    place(fake, "TEST-a.xml")
    fake.vms["harness-t"].files[f"{WORK}/target/surefire-reports/TEST-b.xml"] = ("link", "/etc/passwd")
    fake.then(Behave(), listing("TEST-a.xml", "TEST-b.xml"))
    out = run(adapter, handle, CheckSpec("unit", junit=PAT)).outcome
    assert out.tests is None and "symlink" in out.report_error


def test_a_pattern_outside_the_project_root_is_refused(vm):
    fake, adapter, handle = vm
    fake.then(Behave())
    out = run(adapter, handle, CheckSpec("unit", junit=("../other/*.xml",))).outcome
    assert out.tests is None and "outside the project root" in out.report_error


def test_each_file_is_copied_on_its_own(vm):
    fake, adapter, handle = vm
    names = ["TEST-a.xml", "TEST-b.xml", "TEST-c.xml"]
    place(fake, *names)
    fake.then(Behave(), listing(*names))
    run(adapter, handle, CheckSpec("unit", junit=PAT))
    copies = [c for c in fake.calls if c[1] == "cp"]
    assert len(copies) == 3 and all(c[2].startswith("harness-t:/work/target/surefire-reports/TEST-") for c in copies)


def test_report_locations_are_cleared_in_the_same_run_before_the_command():
    spec = CheckSpec("unit", junit=PAT, coverage="cov.xml")
    text = check_script(spec, "mvn test")
    assert text.index("find . -type f -path './target/surefire-reports/TEST-*.xml' -delete") < text.index("mvn test")
    assert text.index('rm -f -- "$HARNESS_OUT"/cov.xml') < text.index("mvn test")
    assert CLEAR_FAILED in text


def test_a_plain_name_report_is_cleared_too():
    assert clear_commands(CheckSpec("unit", junit="unit.xml")) == ['rm -f -- "$HARNESS_OUT"/unit.xml']


def test_a_check_with_no_reports_has_the_plain_script():
    assert check_script(CheckSpec("lint"), "ruff .") == 'mkdir -p "$HARNESS_OUT" && ruff .'


def test_the_clear_step_is_part_of_the_exec_the_vm_sees(vm):
    fake, adapter, handle = vm
    fake.then(Behave(rc=0), Behave())
    run(adapter, handle, CheckSpec("unit", junit=PAT))
    first = next(c for c in fake.calls if c[1] == "exec" and "timeout" in c)
    assert "-delete" in " ".join(first)


def test_a_failed_clear_is_misconfigured_infra_and_no_stale_file_is_read(vm):
    fake, adapter, handle = vm
    place(fake, "TEST-old.xml")                                       # a stale report the clear failed to remove
    fake.then(Behave(rc=125, err=(CLEAR_FAILED + "\n").encode()), listing("TEST-old.xml"))
    out = run(adapter, handle, CheckSpec("unit", junit=PAT)).outcome
    assert out.tests is None and "cleared" in out.report_error
    assert not [c for c in fake.calls if c[1] == "cp"]


def test_a_stale_plain_report_cannot_be_read_as_evidence_when_the_command_fails_to_write(vm):
    """The clear runs in the VM; the fake does not run shell, so model it with an effect that removes the file."""
    fake, adapter, handle = vm
    path = "/tmp/harness-out/unit.xml"
    fake.vms["harness-t"].files[path] = ("file", case("stale"))
    fake.then(Behave(rc=101, effect=lambda v: v.files.pop(path)))      # what the rm in the script does
    out = run(adapter, handle, CheckSpec("unit", junit="unit.xml")).outcome
    assert out.report_missing and out.tests is None
