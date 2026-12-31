"""Spec: writer-session, session invocation, classification and record (fake `sbx`)."""

import json
from pathlib import Path

import pytest

from fakeinj import FakeInjector
from fakesbx import Behave, FakeSbx
from harness import runstore
from harness.sandbox.sbx import SbxAdapter
from harness.writer import limits
from harness.writer.session import SessionClass, record_session, run_session, session_command
from harness.writer.vm import WriterVM

FIX = Path(__file__).parent / "fixtures" / "claude"
NAME = "harness-20261226T063000Z-ab12cd34-writer"
SECRET = "sk-ant-oat01-FAKESECRET"


def fixture(name: str) -> bytes:
    return (FIX / f"{name}.json").read_bytes()


@pytest.fixture
def env(tmp_path):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create(NAME, agent="claude")
    inj = FakeInjector()
    run = runstore.start_run(tmp_path / "home", "task", "a" * 40, tmp_path)
    return fake, adapter, WriterVM(handle, "b" * 40), inj, run


def go(env, prompt="do it", resume=None, turns=60, left=1000.0, k=1):
    fake, adapter, vm, inj, run = env
    return run_session(adapter, vm, inj, k=k, prompt=prompt, resume_id=resume, turns_left=turns, time_left=left)


def exec_call(fake):
    return [c for c in fake.calls if c[1] == "exec" and "claude" in c][-1]


def test_command_has_the_required_flags_and_resume():
    cmd = session_command(turns_left=48, resume_id="sid-1")
    assert cmd[:2] == ["claude", "-p"] and cmd[cmd.index("--setting-sources") + 1] == ""
    assert cmd[cmd.index("--model") + 1] == "claude-sonnet-5-5"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert cmd[cmd.index("--permission-mode") + 1] == "bypassPermissions"
    assert cmd[cmd.index("--max-turns") + 1] == "48" and cmd[cmd.index("--resume") + 1] == "sid-1"
    assert "--resume" not in session_command(turns_left=5, resume_id=None)


def test_ok_result_and_how_it_is_invoked(env):
    fake, adapter, vm, inj, run = env
    fake.claude = lambda cmd: Behave(out=fixture("success"))
    r = go(env, prompt="SECRET BRIEFING TEXT", turns=48)
    assert r.cls is SessionClass.OK and r.turns == 5 and r.session_id.startswith("79eb071b")
    assert r.cost_usd == pytest.approx(0.0302783)
    call = exec_call(fake)
    assert "SECRET BRIEFING TEXT" not in " ".join(call)                       # never on a command line
    assert "-i" in call and call[call.index("-w") + 1] == "/work"
    envs = [call[i + 1] for i, a in enumerate(call) if a == "-e"]
    assert sorted(envs) == sorted(f"{k}={v}" for k, v in inj.writer_env().items())      # exactly the injector's env
    assert "--max-turns" in call and call[call.index("--max-turns") + 1] == "48"


def test_a_resume_carries_the_previous_session_id(env):
    fake, *_ = env
    fake.claude = lambda cmd: Behave(out=fixture("success"))
    go(env, resume="79eb071b-9f06-4336-bd07-28d4cf8d8f53", k=2)
    call = exec_call(fake)
    assert call[call.index("--resume") + 1] == "79eb071b-9f06-4336-bd07-28d4cf8d8f53"


def test_error_max_turns_with_exit_code_1_is_the_turns_class(env):
    fake, *_ = env
    fake.claude = lambda cmd: Behave(rc=1, out=fixture("max_turns"))
    r = go(env)
    assert r.cls is SessionClass.TURNS and r.subtype == "error_max_turns" and r.turns == 2


def test_a_refusal_is_an_ordinary_ok_result(env):
    fake, *_ = env
    fake.claude = lambda cmd: Behave(out=fixture("refusal"))
    r = go(env)
    assert r.cls is SessionClass.OK and "can't help" in r.message          # the loop sees "no change" next


@pytest.mark.parametrize("out", [b"", b"not json at all", b"[1, 2]", b'{"type": "system"}'])
def test_unparseable_output_is_an_error(env, out):
    fake, *_ = env
    fake.claude = lambda cmd: Behave(rc=1, out=out, err=b"claude: boom")
    r = go(env)
    assert r.cls is SessionClass.ERROR and "no result" in r.detail


def test_other_error_subtypes_are_errors(env):
    fake, *_ = env
    doc = {"type": "result", "subtype": "error_during_execution", "is_error": True, "api_error_status": 401}
    fake.claude = lambda cmd: Behave(rc=1, out=json.dumps(doc).encode())
    r = go(env)
    assert r.cls is SessionClass.ERROR and "401" in r.detail and "error_during_execution" in r.detail


def test_a_json_line_after_noise_is_found(env):
    fake, *_ = env
    fake.claude = lambda cmd: Behave(out=b"sandbox started\n" + fixture("success"))
    assert go(env).cls is SessionClass.OK


def test_timeout_without_traffic_has_no_new_requests(env):
    fake, adapter, vm, inj, run = env
    fake.claude = lambda cmd: Behave(hang=True)
    r = go(env, left=40)
    assert r.cls is SessionClass.TIMEOUT and r.new_requests == 0


def test_timeout_with_traffic_counts_the_requests(env):
    fake, adapter, vm, inj, run = env

    def work(_vm):
        inj.requests += 4
    fake.claude = lambda cmd: Behave(hang=True, effect=work)
    # the hang path in the fake returns before `effect`; model the traffic as arriving during the session
    real = adapter.exec

    def exec_with_traffic(*a, **kw):
        inj.requests += 4
        return real(*a, **kw)
    adapter.exec = exec_with_traffic
    r = go(env, left=40)
    assert r.cls is SessionClass.TIMEOUT and r.new_requests == 4


def test_the_timeout_is_the_smaller_of_the_session_cap_and_the_time_left(env):
    fake, *_ = env
    fake.claude = lambda cmd: Behave(out=fixture("success"))
    go(env, left=90)
    call = exec_call(fake)
    assert call[call.index("timeout") + 3] == "90"
    go(env, left=10 ** 6)
    assert exec_call(fake)[exec_call(fake).index("timeout") + 3] == str(limits.SESSION_TIMEOUT_S)


def test_a_vm_that_died_is_the_died_class(env):
    fake, *_ = env
    fake.probe_failures = 1
    r = go(env)
    assert r.cls is SessionClass.DIED


def test_the_run_secret_is_scrubbed_from_the_agents_message(env):
    fake, *_ = env
    doc = {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "num_turns": 1,
           "result": f"my token is {SECRET} ok"}
    fake.claude = lambda cmd: Behave(out=json.dumps(doc).encode())
    r = go(env)
    assert SECRET not in r.message and "[redacted]" in r.message


def test_the_message_is_truncated_for_the_record(env):
    fake, *_ = env
    doc = {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "num_turns": 1,
           "result": "x" * 10_000}
    fake.claude = lambda cmd: Behave(out=json.dumps(doc).encode())
    assert len(go(env).message) == limits.MESSAGE_RECORD_CAP


def test_record_writes_a_file_and_an_event_with_no_secrets(env):
    fake, adapter, vm, inj, run = env
    fake.claude = lambda cmd: Behave(out=fixture("success"))
    inj.requests = 3
    r = go(env)
    record_session(run, r)
    doc = json.loads((run.path / "session-1.json").read_text())
    assert doc["class"] == "ok" and doc["cost_usd"] == pytest.approx(0.0302783) and doc["turns"] == 5
    assert set(doc["injector"]) == {"before", "after"}
    ev = [json.loads(l) for l in (run.path / "run.jsonl").read_text().splitlines()][-1]
    assert ev["event"] == "writer.session" and ev["cls"] == "ok" and ev["cost_usd"] == pytest.approx(0.0302783)
    everything = (run.path / "session-1.json").read_text() + (run.path / "run.jsonl").read_text()
    assert SECRET not in everything


def test_two_sessions_keep_their_own_costs(env):
    fake, adapter, vm, inj, run = env
    fake.claude = lambda cmd: Behave(out=fixture("success"))
    record_session(run, go(env, k=1))
    other = json.loads(fixture("success"))
    other["total_cost_usd"] = 0.04
    fake.claude = lambda cmd: Behave(out=json.dumps(other).encode())
    record_session(run, go(env, k=2))
    costs = [json.loads((run.path / f"session-{k}.json").read_text())["cost_usd"] for k in (1, 2)]
    assert costs == [pytest.approx(0.0302783), 0.04]


# -- budget cap and cost (change s7-budget-branch-report) ----------------------------------------

def test_the_budget_cap_is_passed_per_call():
    cmd = session_command(turns_left=5, resume_id="sid", budget_cap=3.8)
    assert cmd[cmd.index("--max-budget-usd") + 1] == "3.8"
    assert session_command(turns_left=5, resume_id=None, budget_cap=10.0)[-1] == "10"
    assert "--max-budget-usd" not in session_command(turns_left=5, resume_id=None)


def test_error_max_budget_usd_is_the_budget_class_not_infra(env):
    fake, *_ = env
    fake.claude = lambda cmd: Behave(rc=1, out=fixture("max_budget"))
    r = go(env)
    assert r.cls is SessionClass.BUDGET and r.subtype == "error_max_budget_usd"
    assert r.cost_usd == pytest.approx(0.0634) and r.message == ""


def test_the_session_passes_the_cap_to_claude(env):
    fake, *_ = env
    fake.claude = lambda cmd: Behave(out=fixture("success"))
    fake_run = go(env, k=1)
    assert fake_run.cls is SessionClass.OK
    from harness.writer.session import run_session
    _f, adapter, vm, inj, _run = env
    run_session(adapter, vm, inj, k=2, prompt="x", resume_id=None, turns_left=5, time_left=100.0, budget_cap=2.5)
    call = exec_call(fake)
    assert call[call.index("--max-budget-usd") + 1] == "2.5"


def test_usage_keeps_only_bounded_integer_keys(env):
    fake, *_ = env
    doc = {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "total_cost_usd": 0.1,
           "num_turns": 1, "result": "ok",
           "usage": {"input_tokens": 3, "output_tokens": 7, "service_tier": "standard", "cache_read_input_tokens": True,
                     "cache_creation": {"x": 1}}}
    fake.claude = lambda cmd: Behave(out=json.dumps(doc).encode())
    assert go(env).usage == {"input_tokens": 3, "output_tokens": 7}


def test_record_holds_total_session_cost_usage_and_cap(env):
    from dataclasses import replace
    fake, adapter, vm, inj, run = env
    fake.claude = lambda cmd: Behave(out=fixture("success"))
    r = replace(go(env), budget_cap_usd=3.8, cost_usd_session=0.0026)
    record_session(run, r)
    doc = json.loads((run.path / "session-1.json").read_text())
    assert doc["cost_usd"] == doc["cost_usd_total"] == pytest.approx(0.0302783)
    assert doc["cost_usd_session"] == 0.0026 and doc["budget_cap_usd"] == 3.8 and "input_tokens" in doc["usage"]
