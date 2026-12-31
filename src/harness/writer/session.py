"""Run one writer session and classify what came back (design D6, D7).

``claude -p`` prints one JSON result. It is parsed first and the exit code is only a fallback: running out
of turns exits 1 but still prints a result (spike C). A timeout is ambiguous (a slow session and a dead
injector look alike), so the result carries the injector's counters from before and after.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum

from .. import safefs
from ..models import WRITER_MODEL
from ..sandbox.base import SandboxAdapter, SandboxError
from ..verdict.types import RunState
from . import limits
from .vm import WriterVM


class SessionClass(str, Enum):
    OK = "ok"
    TURNS = "turns"
    TIMEOUT = "timeout"
    DIED = "died"
    BUDGET = "budget"        # the session stopped on its own ``--max-budget-usd`` cap
    ERROR = "error"


@dataclass(frozen=True)
class Counters:
    requests: int = 0
    denied: int = 0
    upstream_errors: int = 0


@dataclass(frozen=True)
class SessionResult:
    k: int
    cls: SessionClass
    session_id: str | None = None
    subtype: str | None = None
    turns: int = 0
    cost_usd: float | None = None
    duration_s: float = 0.0
    message: str = ""
    detail: str = ""                      # why a non-ok class (host-made text, or a short excerpt)
    before: Counters = Counters()
    after: Counters = Counters()
    usage: dict | None = None             # this call's own token usage (bounded keys), not cumulative
    budget_cap_usd: float | None = None   # the ``--max-budget-usd`` this session was given (set by the loop)
    cost_usd_session: float | None = None  # this session's own cost: its total minus the chain's previous total

    @property
    def new_requests(self) -> int:
        return self.after.requests - self.before.requests

    @property
    def new_denied(self) -> int:
        return self.after.denied - self.before.denied


def session_command(*, turns_left: int, resume_id: str | None, model: str = WRITER_MODEL,
                    budget_cap: float | None = None) -> list[str]:
    cmd = ["claude", "-p", "--setting-sources", "", "--model", model, "--output-format", "json",
           "--permission-mode", "bypassPermissions", "--max-turns", str(max(1, int(turns_left)))]
    if budget_cap is not None:
        cmd += ["--max-budget-usd", f"{budget_cap:.4f}".rstrip("0").rstrip(".") or "0"]      # per call, not per conversation (verified)
    if resume_id:
        cmd += ["--resume", resume_id]
    return cmd


def _counters(injector) -> Counters:
    a = injector.activity()
    return Counters(a.requests, a.denied, a.upstream_errors)


def _parse(stdout: str) -> dict | None:
    """The result object: the whole output, else its last non-empty line."""
    text = stdout.strip()
    for candidate in (text, *(l for l in reversed(text.splitlines()) if l.strip())):
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("type", "result") == "result":
            return obj
        return None
    return None


USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def _usage(raw) -> dict | None:
    """The integer token counts of one call (bounded keys only)."""
    if not isinstance(raw, dict):
        return None
    return {k: raw[k] for k in USAGE_KEYS if isinstance(raw.get(k), int) and not isinstance(raw.get(k), bool)}


def _scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def run_session(adapter: SandboxAdapter, vm: WriterVM, injector, *, k: int, prompt: str, resume_id: str | None,
                turns_left: int, time_left: float, budget_cap: float | None = None) -> SessionResult:
    """Run (or resume) the writer once. Never raises for a bad result; raises ``SandboxError`` only if the
    adapter itself fails in a way that is not a run state."""
    secrets = list(injector.writer_env().values())
    before = _counters(injector)
    timeout = max(1.0, min(float(limits.SESSION_TIMEOUT_S), float(time_left)))
    res = adapter.exec(vm.handle, session_command(turns_left=turns_left, resume_id=resume_id, budget_cap=budget_cap),
                       timeout=timeout,
                       stdin=prompt.encode("utf-8"), env=injector.writer_env(), workdir=vm.workdir)
    after = _counters(injector)
    base = dict(k=k, duration_s=res.duration, before=before, after=after)

    if res.run_state is RunState.TIMED_OUT:
        return SessionResult(cls=SessionClass.TIMEOUT, detail=f"no result within {timeout:.0f}s", **base)
    if res.run_state is RunState.SANDBOX_DIED:
        return SessionResult(cls=SessionClass.DIED, detail=res.reason or "the writer VM stopped", **base)

    obj = _parse(res.stdout_text)
    if obj is None:
        tail = _scrub(res.stderr_text.strip()[-300:], secrets)
        return SessionResult(cls=SessionClass.ERROR, detail=f"no result (exit {res.exit_code}): {tail}".strip(), **base)

    subtype = obj.get("subtype") if isinstance(obj.get("subtype"), str) else None
    fields = dict(
        session_id=obj.get("session_id") if isinstance(obj.get("session_id"), str) else None,
        subtype=subtype,
        turns=obj.get("num_turns") if isinstance(obj.get("num_turns"), int) else 0,
        cost_usd=float(obj["total_cost_usd"]) if isinstance(obj.get("total_cost_usd"), (int, float)) else None,
        message=_scrub(str(obj.get("result") or ""), secrets)[:limits.MESSAGE_RECORD_CAP],
        usage=_usage(obj.get("usage")),
    )
    is_error = bool(obj.get("is_error"))
    if subtype == "success" and not is_error:
        return SessionResult(cls=SessionClass.OK, **fields, **base)
    if subtype == "error_max_turns":
        return SessionResult(cls=SessionClass.TURNS, detail="the agent ran out of turns", **fields, **base)
    if subtype == "error_max_budget_usd":
        return SessionResult(cls=SessionClass.BUDGET, detail="the session stopped on its budget cap",
                             **fields, **base)
    detail = f"session ended with {subtype or 'an error'}"
    if obj.get("api_error_status"):
        detail += f" (API status {obj['api_error_status']})"
    return SessionResult(cls=SessionClass.ERROR, detail=detail, **fields, **base)


def record_session(run, result: SessionResult) -> None:
    """Write ``session-<k>.json`` and log ``writer.session``. No token or secret goes in either."""
    doc = {
        "k": result.k, "class": result.cls.value, "session_id": result.session_id, "subtype": result.subtype,
        "turns": result.turns, "cost_usd": result.cost_usd,          # cumulative for the conversation: do not sum
        "cost_usd_total": result.cost_usd, "cost_usd_session": result.cost_usd_session,
        "usage": result.usage, "budget_cap_usd": result.budget_cap_usd,
        "duration_s": round(result.duration_s, 3),
        "detail": result.detail, "message": result.message,
        "injector": {"before": result.before.__dict__, "after": result.after.__dict__},
    }
    safefs.write_new(run.root, run.rel / f"session-{result.k}.json", json.dumps(doc, indent=2) + "\n")
    run.log("writer.session", k=result.k, cls=result.cls.value, session_id=result.session_id,
            subtype=result.subtype, turns=result.turns, cost_usd=result.cost_usd,
            cost_usd_session=result.cost_usd_session, budget_cap_usd=result.budget_cap_usd,
            duration_s=round(result.duration_s, 3), requests=result.new_requests, denied=result.new_denied,
            detail=result.detail)
