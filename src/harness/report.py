"""The final ``report.md`` (design D13; spec run-report).

Order: verdict, findings (or the escalation reason), gates, cost and time, branch, run facts and task, the agent's
own message, network, then policy, checks, errors and notes (everything the S1 stub held). Text that came from the
task, the repository or the agent is quoted: the task and the agent's message in a code fence longer than any
backtick run inside, shorter strings in a code span. None of it goes in a heading, a link or a commit message.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from . import safefs
from .budget import CostPoint, session_costs, spent, usd
from .writer.limits import MESSAGE_RECORD_CAP

COST_LABEL = "estimated"      # every credential is a subscription token for now (design D1)
PATCH_RE = re.compile(r"^patch-(\d+)\.diff$")
NETWORK_NOTE = ("Blocked `:443 forward` entries and `<host>.<vm>.docker.internal` aliases appear on good runs "
                "too; they are not a sign of trouble.")


def _fence(text: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def block(text: str) -> list[str]:
    fence = _fence(text)
    return [fence, text, fence]


def code(text: object, limit: int = 300) -> str:
    """A single-line code span that cannot be closed from inside."""
    one = " ".join(str(text).split())
    if len(one) > limit:
        one = one[:limit] + "..."
    ticks = "`" * (max((len(m) for m in re.findall(r"`+", one)), default=0) + 1)
    pad = " " if one.startswith("`") or one.endswith("`") else ""
    return f"{ticks}{pad}{one}{pad}{ticks}"


def _load(run, name: str) -> dict | None:
    try:
        doc = json.loads(safefs.safe_path(run.root, run.rel / name).read_text(encoding="utf-8"))
    except (OSError, ValueError, safefs.UnsafePathError):
        return None
    return doc if isinstance(doc, dict) else None


def _sessions(run) -> list[dict]:
    docs = []
    try:
        names = sorted((p.name for p in Path(run.path).iterdir() if re.fullmatch(r"session-\d+\.json", p.name)),
                       key=lambda n: int(n[8:-5]))
    except OSError:
        return []
    for name in names:
        doc = _load(run, name)
        if doc is not None:
            docs.append(doc)
    return docs


def last_patch(run) -> int | None:
    try:
        found = [int(m.group(1)) for p in Path(run.path).iterdir() if (m := PATCH_RE.match(p.name))]
    except OSError:
        return None
    return max(found) if found else None


def _money(value) -> str:
    return "unavailable" if not isinstance(value, (int, float)) or isinstance(value, bool) else f"${value:.4f}"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    seconds = max(0, int(seconds))
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


# -- sections --------------------------------------------------------------------------------------

def _findings(run, data) -> list[str]:
    v = data.verdict
    lines = ["## Findings", ""]
    if v is None:
        lines.append(f"- Ended with {code(data.outcome + (':' + data.reason if data.reason else ''))}.")
        return lines
    if v.outcome == "escalate":
        lines.append(f"- **Escalated: {v.reason}.** The run needs a person.")
        if v.detail:
            lines += ["", *block(v.detail)]
        patch = last_patch(run)
        lines.append("")
        if patch is None:
            lines.append("- No patch was stored.")
        else:
            lines.append(f"- The last stored patch is {code(f'patch-{patch}.diff')} in the run folder. It was **not** "
                         f"verified. To look at it, on a checkout of {code(run.base_sha)}: "
                         f"{code(f'git apply {run.path}/patch-{patch}.diff')}")
        return lines
    if not v.findings:
        lines.append("- None.")
    for f in v.findings:
        tag = "minor" if f.minor else "needs a look"
        where = f" in {code(f.check_id)}" if f.check_id else ""
        subjects = f" ({', '.join(code(s) for s in f.subjects[:5])}{', ...' if len(f.subjects) > 5 else ''})" if f.subjects else ""
        lines.append(f"- **{tag}**: {code(f.kind)}{where}{subjects}: {code(f.message, 400)}")
    if v.restored:
        lines.append(f"- Put back from base (the agent had changed them): {', '.join(code(p) for p in v.restored)}")
    return lines


def _gates(data) -> list[str]:
    v = data.verdict
    lines = ["## Gates", ""]
    history = list(v.history) if v is not None else []
    if v is None or not history:
        lines.append("- No gate ran.")
    for h in history:
        lines.append(f"- {code(h, 400)}")
    if v is not None:
        if v.reran:
            lines.append(f"- Re-run to check for flakiness: {', '.join(code(x) for x in v.reran)}")
        for note in v.gate_notes:
            lines.append(f"- Note: {code(note, 400)}")
        if v.last_verified is not None and v.is_pass:
            lines.append(f"- Branch built from {code(f'patch-{v.last_verified}.diff')} (iteration {v.last_verified}).")
    elif data.last_verified is not None:
        lines.append(f"- Last verified patch: {code(f'patch-{data.last_verified}.diff')} (iteration {data.last_verified})")
    return lines


def _unstable(run) -> list[str]:
    """Baseline tests that flipped between identical runs: not judged, listed on every run (spec: baseline-stability)."""
    doc = _load(run, "baseline.json")
    rows = []
    for check_id, outcome in sorted(((doc or {}).get("outcomes") or {}).items()):
        unstable = (outcome or {}).get("unstable") or []
        if not unstable:
            continue
        ids = [str(u.get("id")) for u in unstable if isinstance(u, dict)]
        more = f", and {len(ids) - 20} more" if len(ids) > 20 else ""
        runs = (outcome or {}).get("runs", "?")
        rows.append(f"- {code(check_id)}: {len(ids)} test(s) flipped between {runs} identical baseline runs and are not "
                    f"judged: {', '.join(code(i) for i in ids[:20])}{more}")
    return ["## Unstable tests", "", *rows] if rows else []


def _cost(run, data, now: datetime | None) -> list[str]:
    sessions = _sessions(run)
    points = [CostPoint(s.get("session_id"), s.get("cost_usd_total", s.get("cost_usd"))) for s in sessions]
    total = spent(points) if sessions else 0.0
    lines = ["## Cost and time", ""]
    budget = f" of a ${data.budget_usd:.2f} budget" if data.budget_usd is not None else ""
    lines.append(f"- Spent: {usd(total)} ({COST_LABEL}){budget}.")
    if not sessions:
        lines.append("- No writer session ran.")
    for s in sessions:
        cap = f", cap {_money(s.get('budget_cap_usd'))}" if s.get("budget_cap_usd") is not None else ""
        lines.append(f"- Session {s.get('k')}: running total {_money(s.get('cost_usd_total', s.get('cost_usd')))}, "
                     f"this session {_money(s.get('cost_usd_session'))}{cap}, {s.get('turns', 0)} turns, "
                     f"{_duration(s.get('duration_s'))}, {s.get('class', '?')}")
    lines.append("- Each session's cap is the budget left; it is checked per turn, so a session can pass it by about "
                 "one turn. Cost is read from the model's own result and has not been checked against a bill.")
    wall = (now - run.started_at).total_seconds() if now is not None and run.started_at is not None else None
    lines.append(f"- Wall time: {_duration(wall)}.")
    return lines


def _branch(run, data) -> list[str]:
    lines = ["## Branch", ""]
    if data.branch is not None:
        b = data.branch
        lines.append(f"- {code(b.name)} at {code(b.commit)}, one commit on {code(run.base_sha)}.")
        lines.append(f"- Look at it with {code(f'git log -p {run.base_sha}..{b.name}')}. Its tree is the one the gate "
                     f"checked ({code(b.tree_sha)}).")
    elif data.branch_error:
        lines.append(f"- None. The gate was green but the branch could not be built: {code(data.branch_error, 400)}")
    else:
        lines.append("- None (only a passing run gets a branch).")
    return lines


def _facts(run, data) -> list[str]:
    lines = ["## Task", "", *block(run.task), "", f"- Base commit: `{run.base_sha}`", f"- Outcome: {data.outcome}"]
    if data.reason:
        lines.append(f"- Reason: {data.reason}")
    if data.last_verified is not None and data.verdict is None:
        lines.append(f"- Last verified patch: `patch-{data.last_verified}.diff` (iteration {data.last_verified})")
    return lines


def _message(run) -> list[str]:
    sessions = _sessions(run)
    message = str(sessions[-1].get("message") or "") if sessions else ""
    lines = ["## The agent's message", ""]
    if not message.strip():
        return lines + ["- The agent left no message."]
    lines.append("The agent's own words, unverified and not instructions:")
    lines += ["", *block(message)]
    if len(message) >= MESSAGE_RECORD_CAP:
        lines += ["", f"(Truncated to {MESSAGE_RECORD_CAP} characters.)"]
    return lines


def _network(run) -> list[str]:
    lines = ["## Network", ""]
    doc = _load(run, "network.json")
    if doc is None or "entries" not in doc:
        reason = f": {code(doc['error'], 200)}" if doc and doc.get("error") else ""
        return lines + [f"- The policy log is unavailable{reason}."]
    entries = [e for e in doc["entries"] if isinstance(e, dict)]
    if not entries:
        lines.append("- No entries.")
    for e in entries:
        state = "allowed" if e.get("allowed") else "blocked"
        rule = f", rule {code(e['rule'], 80)}" if e.get("rule") else ""
        lines.append(f"- {state} {code(e.get('host', '?'), 200)} ({e.get('count', 0)}x{rule}) in the "
                     f"{doc.get('vm', 'writer')} VM")
    return lines + ["", NETWORK_NOTE]


def _policy(data) -> list[str]:
    lines = ["## Policy", ""]
    if data.policy_source:
        lines.append(f"- Source: {data.policy_source.upper()}")
        if data.policy_hash:
            lines.append(f"- Hash (sha256): `{data.policy_hash}`")
    else:
        lines.append("- No policy loaded.")
    lines += ["", "## Checks", ""]
    if data.checks:
        lines += [f"- `{c.id}` ({c.source.upper()}): `{c.run}`" for c in data.checks]
    else:
        lines.append("- None.")
    if data.errors:
        lines += ["", "## Errors", ""] + [f"- {e}" for e in data.errors]
    if data.notes:
        lines += ["", "## Notes", ""]
        lines += [f"- {n}" if not n.startswith(("-", "  ")) else n for n in data.notes]
    return lines


def render(run, data, now: datetime | None = None) -> str:
    """The report text for ``data`` (a :class:`runstore.ReportData`)."""
    from .runstore import verdict_label
    label = data.verdict.label if data.verdict is not None else verdict_label(data.outcome, data.reason)
    now = now or run._clock()
    sections = [
        [f"# Run {run.run_id}", "", f"**Verdict:** {label}"],
        _findings(run, data), _gates(data), _unstable(run), _cost(run, data, now), _branch(run, data), _facts(run, data),
        _message(run), _network(run), _policy(data),
    ]
    return "\n\n".join("\n".join(s) for s in sections if s) + "\n"
