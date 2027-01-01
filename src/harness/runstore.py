"""Run store: host-made run IDs, the run folder, ``run.jsonl`` and the report stub.

Layout (design D10): ``<root>/runs/<run-id>/{run.jsonl,report.md}``. Every write
goes through :mod:`harness.safefs`.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from . import safefs

RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")

EVENTS = frozenset(
    {"run.started", "policy.notice", "policy.loaded", "policy.invalid", "run.ended",
     "sandbox.creating", "sandbox.created", "sandbox.destroyed", "sandbox.destroy_failed", "sandbox.network_revoked", "sandbox.restarted", "sandbox.reattached",
     "baseline.started", "baseline.cached", "baseline.ended", "baseline.check", "baseline.probe", "baseline.image-changed", "prelude.guard", "prelude.apt-timeout", "gate.vm", "writer.vm", "gate.started", "gate.check", "gate.ended",
     "injector.started", "injector.stopped", "injector.probe",
     "writer.started", "writer.session", "writer.reattached", "writer.patch", "loop.decision", "loop.ended",
     "branch.built", "branch.failed", "hosts.denied"}
)

OUTCOME_STARTED = "started"
OUTCOME_GATED = "gated"      # last gate green, verified patch stored; the final verdict is S7
OUTCOME_PASS = "pass"                     # gated, branch built, only minor findings (S7)
OUTCOME_PASS_WITH_FINDINGS = "pass-with-findings"
OUTCOME_DIAGNOSED = "diagnosed"             # a `harness doctor --baseline` run: no writer, no verdict
OUTCOME_ESCALATE = "escalate"

Clock = Callable[[], datetime]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def store_root(env: dict[str, str] | None = None) -> Path:
    """The store root: ``$HARNESS_HOME`` or ``~/.harness``."""
    env = os.environ if env is None else env
    home = env.get("HARNESS_HOME")
    return Path(home).expanduser() if home else Path.home() / ".harness"


def generate_run_id(now: datetime | None = None) -> str:
    """UTC timestamp to the second plus 8 random hex chars (design D9)."""
    now = now or _utcnow()
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"


def verdict_label(outcome: str, reason: str | None) -> str:
    if outcome == OUTCOME_ESCALATE:
        return f"ESCALATE({reason})"
    return outcome.upper()


@dataclass(frozen=True)
class ReportCheck:
    id: str
    source: str
    run: str


@dataclass
class ReportData:
    outcome: str
    reason: str | None = None
    policy_source: str | None = None
    policy_hash: str | None = None
    checks: Sequence[ReportCheck] = ()
    errors: Sequence[str] = ()
    notes: Sequence[str] = ()
    last_verified: int | None = None     # iteration of the last green gate (outcome ``gated``)
    verdict: Any = None                  # a ``final_verdict.Verdict`` once the loop has ended (S7)
    branch: Any = None                   # a ``branch.Branch`` when one was built
    branch_error: str | None = None
    budget_usd: float | None = None


@dataclass
class Run:
    run_id: str
    root: Path
    base_sha: str
    task: str
    _clock: Clock = field(default=_utcnow, repr=False)
    ended: bool = field(default=False, repr=False)
    started_at: datetime | None = field(default=None, repr=False)

    @property
    def rel(self) -> Path:
        return Path("runs") / self.run_id

    @property
    def path(self) -> Path:
        return self.root / self.rel

    def log(self, event: str, **fields: Any) -> None:
        """Append one event line to ``run.jsonl`` and flush."""
        if event not in EVENTS:
            raise ValueError(f"unknown event: {event}")
        record = {"ts": self._clock().strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "event": event, **fields}
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        safefs.append_text(self.root, self.rel / "run.jsonl", line)

    def end(self, data: ReportData) -> Path:
        """Log ``run.ended`` then write the ``report.md`` stub. Call once."""
        if self.ended:
            raise RuntimeError("run already ended")
        self.log("run.ended", outcome=data.outcome, reason=data.reason,
                 verdict=verdict_label(data.outcome, data.reason))
        self.ended = True
        return safefs.write_new(self.root, self.rel / "report.md", render_report(self, data))


def start_run(
    root: Path,
    task: str,
    base_sha: str,
    cwd: Path,
    *,
    now: Callable[[], datetime] = _utcnow,
) -> Run:
    """Create the run folder and log ``run.started``.

    The ID is generated here, never accepted from outside. Folder creation is
    exclusive and refuses symlinks.
    """
    root = Path(root)
    root.mkdir(mode=safefs.DIR_MODE, parents=True, exist_ok=True)
    root = root.resolve()
    started = now()
    run_id = generate_run_id(started)
    safefs.make_dir(root, Path("runs") / run_id, exclusive=True)
    run = Run(run_id=run_id, root=root, base_sha=base_sha, task=task, _clock=now, started_at=started)
    run.log("run.started", run_id=run_id, base_sha=base_sha, task=task, cwd=str(cwd))
    return run


def render_report(run: Run, data: ReportData) -> str:
    """The report text (layout and rules in ``report.py``)."""
    from . import report              # imported here: report.py reads constants from this module's neighbours
    return report.render(run, data)
