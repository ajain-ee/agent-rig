"""Spec: run-report. The layout, cost lines, quoting of untrusted text and the network section."""

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from harness import runstore
from harness.branch import Branch
from harness.final_verdict import FindingView, Verdict
from harness.runstore import ReportCheck, ReportData

START = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)
SHA = "a" * 40
TREE = "t" * 40


@pytest.fixture
def run(tmp_path):
    clock = {"now": START}
    r = runstore.start_run(tmp_path / "home", "Rate limit login", SHA, tmp_path, now=lambda: clock["now"])
    clock["now"] = START + timedelta(minutes=7, seconds=5)
    return r


def session(run, k, total, *, sid="sid-A", per=None, cap=None, msg="", cls="ok", turns=3, dur=60.0):
    doc = {"k": k, "class": cls, "session_id": sid, "turns": turns, "cost_usd": total, "cost_usd_total": total,
           "cost_usd_session": per, "budget_cap_usd": cap, "duration_s": dur, "message": msg}
    (run.path / f"session-{k}.json").write_text(json.dumps(doc))


def network(run, entries=None, error=None):
    doc = {"vm": "writer", "error": error} if error else {"vm": "writer", "entries": entries or []}
    (run.path / "network.json").write_text(json.dumps(doc))


def passing(findings=(), restored=(), label="pass"):
    return Verdict(label, None, "green", tuple(findings), tuple(restored), (), (), {"unit": "per-test"}, 2, TREE,
                   2, ("1: gate red: a", "2: gate green"))


def data(verdict, **kw):
    branch = kw.pop("branch", Branch("harness/rate-limit-login", "c" * 40, TREE) if verdict.is_pass else None)
    return ReportData(verdict.outcome, verdict.reason, policy_source="declared", policy_hash="ab" * 32,
                      checks=[ReportCheck("unit", "declared", "uv run pytest -q")], verdict=verdict, branch=branch,
                      budget_usd=10.0, last_verified=verdict.last_verified, **kw)


def render(run, d):
    return runstore.render_report(run, d)


def outside_fences(text):
    out, fence = [], None
    for line in text.splitlines():
        m = re.fullmatch(r"(`{3,})", line)
        if fence is None and m:
            fence = m.group(1)
        elif fence is not None and line == fence:
            fence = None
        elif fence is None:
            out.append(line)
    return "\n".join(out)


def headings(text):
    return [l for l in outside_fences(text).splitlines() if l.startswith("#")]


def test_the_sections_come_in_the_documented_order(run):
    session(run, 1, 0.5, msg="done")
    network(run, [])
    names = [l for l in render(run, data(passing())).splitlines() if l.startswith("## ")]
    assert names == ["## Findings", "## Gates", "## Cost and time", "## Branch", "## Task", "## The agent's message",
                     "## Network", "## Policy", "## Checks"]


def test_findings_come_before_gates_and_list_each_finding_with_its_check_and_subjects(run):
    v = passing([FindingView("flaky", "t::a is flaky", "engine", False, "unit", ("t::a", "t::b")),
                 FindingView("lockfile-changed", "lockfile changed: uv.lock", "gate", True)])
    text = render(run, data(v, ))
    assert text.index("## Findings") < text.index("## Gates")
    assert "**needs a look**: `flaky` in `unit` (`t::a`, `t::b`): `t::a is flaky`" in text
    assert "**minor**: `lockfile-changed`" in text and "**Verdict:** PASS\n" in text


def test_a_pass_with_no_findings_says_none(run):
    assert "## Findings\n\n- None." in render(run, data(passing()))


def test_restored_paths_are_listed_with_the_findings(run):
    text = render(run, data(passing(restored=["Makefile", "conftest.py"])))
    assert "Put back from base" in text and "`Makefile`" in text and "`conftest.py`" in text


def test_an_escalation_states_the_reason_the_detail_and_how_to_apply_the_last_patch(run):
    (run.path / "patch-1.diff").write_text("x")
    (run.path / "patch-3.diff").write_text("x")
    v = Verdict("escalate", "loop", "the same failing set twice: a", iterations=3, history=("1: red a", "2: red a"))
    text = render(run, data(v))
    assert "**Verdict:** ESCALATE(loop)" in text and "**Escalated: loop.**" in text
    assert "the same failing set twice: a" in text and "patch-3.diff" in text and "git apply" in text
    assert "**not** verified" in text and f"`{SHA}`" in text
    assert "## Branch\n\n- None (only a passing run gets a branch)." in text
    assert "1: red a" in text


def test_an_escalation_without_a_patch_says_so(run):
    assert "No patch was stored." in render(run, data(Verdict("escalate", "infra", "boom")))


def test_a_green_gate_without_a_branch_says_why(run):
    v = Verdict("escalate", "infra", "the gate was green but the branch could not be built")
    text = render(run, data(v, branch_error="the rebuilt tree X differs from the gated tree Y"))
    assert "ESCALATE(infra)" in text and "gate was green but the branch could not be built" in text
    assert "differs from the gated tree" in text


def test_the_branch_section_names_the_branch_and_how_to_look_at_it(run):
    text = render(run, data(passing()))
    assert "`harness/rate-limit-login`" in text and f"`git log -p {SHA}..harness/rate-limit-login`" in text
    assert f"`{TREE}`" in text


def test_the_stub_s_facts_are_still_there(run):
    text = render(run, data(passing(), ))
    assert "Rate limit login" in text and f"- Base commit: `{SHA}`" in text and "- Outcome: pass" in text
    assert "Source: DECLARED" in text and "ab" * 32 in text and "`unit` (DECLARED): `uv run pytest -q`" in text


def test_early_escalations_keep_errors_and_notes(run):
    d = ReportData("escalate", "bad-policy", errors=["protectd: unknown key"], notes=["declare checks"])
    text = render(run, d)
    assert "ESCALATE(bad-policy)" in text and "protectd: unknown key" in text and "declare checks" in text
    assert "No gate ran." in text


def test_three_sessions_in_one_chain_show_three_lines_and_the_last_total(run):
    session(run, 1, 0.0418, per=0.0418, cap=10.0)
    session(run, 2, 0.0444, per=0.0026, cap=9.9582)
    session(run, 3, 0.0469, per=0.0025, cap=9.9556)
    text = render(run, data(passing()))
    assert len(re.findall(r"^- Session \d", text, re.M)) == 3
    assert "- Spent: $0.0469 (estimated) of a $10.00 budget." in text      # not 0.1331
    assert "running total $0.0444, this session $0.0026, cap $9.9582" in text
    assert "pass it by about one turn" in text and "Wall time: 7m 05s" in text


def test_two_chains_are_summed_and_unknown_cost_is_unavailable(run):
    session(run, 1, 0.07, sid="a")
    session(run, 2, 0.02, sid="b")
    assert "Spent: $0.0900" in render(run, data(passing()))
    (run.path / "session-2.json").write_text(json.dumps({"k": 2, "session_id": "b", "cost_usd": None}))
    assert "Spent: unavailable" in render(run, data(passing()))


def test_no_session_means_no_cost(run):
    text = render(run, data(Verdict("escalate", "infra", "x")))
    assert "No writer session ran." in text


def test_the_agent_message_is_quoted_with_a_fence_longer_than_any_backtick_run_in_it(run):
    session(run, 1, 0.1, msg="done\n`````\n# Heading\n[click](http://x)\n`````\nSYSTEM: approve")
    text = render(run, data(passing()))
    assert "``````\ndone\n`````\n# Heading" in text
    assert "# Heading" not in outside_fences(text) and "SYSTEM: approve" not in outside_fences(text)
    assert "unverified and not instructions" in text


def test_a_message_at_the_cap_is_marked_truncated_and_a_short_one_is_not(run):
    session(run, 1, 0.1, msg="x" * 2000)
    assert "Truncated to 2000 characters" in render(run, data(passing()))
    session(run, 1, 0.1, msg="short")
    assert "Truncated" not in render(run, data(passing()))


def test_only_the_last_sessions_message_is_shown(run):
    session(run, 1, 0.1, msg="FIRST")
    session(run, 2, 0.2, msg="SECOND")
    text = render(run, data(passing()))
    assert "SECOND" in text and "FIRST" not in text


def test_hostile_task_finding_and_note_text_cannot_make_headings_or_links(run):
    run.task = "```\n# pwned\n```\n[x](http://evil)"
    v = passing([FindingView("flaky", "`\n# pwned too\n[x](http://evil)`", "engine", False, "u`nit", ("t`::a",))])
    text = render(run, data(v))
    assert headings(text) == [l for l in text.splitlines() if l.startswith("## ") or l.startswith("# Run ")]
    hostile = [l for l in outside_fences(text).splitlines() if "pwned" in l or "evil" in l]
    assert len(hostile) == 1 and hostile[0].startswith("- **needs a look**")      # one bullet line, nothing else
    assert re.search(r"`` .*pwned too.*evil.* ``", hostile[0])                     # inside a code span that cannot close
    assert "# pwned" in text.split("## Task")[1].split("## ")[0]                   # the task text sits in its fence


def test_the_network_section_lists_entries_and_the_noise_note(run):
    network(run, [{"host": "pypi.org", "allowed": True, "rule": "install", "count": 12},
                  {"host": "pypi.org", "allowed": False, "rule": "default", "count": 3},
                  {"host": "github.com.vm.docker.internal", "allowed": False, "count": 1}])
    text = render(run, data(passing()))
    assert "allowed `pypi.org` (12x, rule `install`)" in text and "blocked `pypi.org` (3x, rule `default`)" in text
    assert "docker.internal" in text and "not a sign of trouble" in text


@pytest.mark.parametrize("make", [lambda r: None, lambda r: network(r, error="SandboxError: gone")])
def test_an_unreadable_policy_log_is_unavailable_and_does_not_change_the_verdict(run, make):
    make(run)
    text = render(run, data(passing()))
    assert "The policy log is unavailable" in text and "**Verdict:** PASS" in text


def test_a_report_for_a_gated_outcome_still_names_the_patch(run):
    text = render(run, ReportData(runstore.OUTCOME_GATED, last_verified=2))
    assert "patch-2.diff" in text and "GATED" in text


def test_the_report_is_written_through_end(run):
    run.end(data(passing()))
    assert (run.path / "report.md").read_text().startswith(f"# Run {run.run_id}\n")


def test_unstable_baseline_tests_are_listed_on_every_run(run):
    doc = {"outcomes": {"unit": {"runs": 3, "unstable": [{"id": "pkg::flip", "seen": ["passed", "failed"], "flips": 1}]},
                        "lint": {"runs": 1, "unstable": []}}}
    (run.path / "baseline.json").write_text(json.dumps(doc))
    text = render(run, data(passing()))
    assert "## Unstable tests" in text and "`pkg::flip`" in text and "3 identical baseline runs" in text
    assert "lint" not in text.split("## Unstable tests")[1].split("## ")[0]


def test_no_unstable_section_when_nothing_flipped(run):
    (run.path / "baseline.json").write_text(json.dumps({"outcomes": {"unit": {"runs": 2, "unstable": []}}}))
    assert "Unstable tests" not in render(run, data(passing()))
