"""The writer phase of ``harness run``: baseline, injector, writer VM, loop (design D14, spec writer-loop).

Order matters for cleanup: the writer VM is destroyed (end of its ``with``) before the injector stops.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import safefs
from .gate.baseline import BaselineCache, BaselineInfra, BaselineUnstable, run_baseline
from .gate.gate import GateInfra, ImageMismatch, run_gate, runnable_checks
from .gate.intake import forget_intake
from .recipe import HostsNotApproved, RecipeError
from .injector import InjectorUnreachable, model_injector
from .injector.credential import CredentialError
from .loop import LoopOutcome, run_loop
from .runstore import OUTCOME_ESCALATE
from .sandbox.base import SandboxError, require
from .sandbox.sbx import SbxAdapter, SubprocessRunner
from .writer.briefing import build_briefing
from .writer.limits import limits_for
from .writer.vm import ensure_ready, writer_vm


def _infra(detail: str) -> LoopOutcome:
    return LoopOutcome(OUTCOME_ESCALATE, "infra", detail, None, 0, (f"0: {detail}",))


def _record_network(adapter, run, vm) -> None:
    """Keep the writer VM's policy log for the report; it cannot be read once the VM is gone. Never fails the run."""
    try:
        doc = {"vm": "writer", "entries": [
            {"host": e.host, "allowed": e.allowed, "rule": e.rule, "reason": e.reason, "count": e.count}
            for e in adapter.policy_log(vm.handle)]}
    except Exception as exc:                  # noqa: BLE001 - the log is evidence for the reader, not for the verdict
        doc = {"vm": "writer", "error": f"{type(exc).__name__}: {exc}"[:300]}
    try:
        safefs.write_new(run.root, run.rel / "network.json", json.dumps(doc, indent=2) + "\n")
    except (OSError, safefs.UnsafePathError):
        pass


class _ImageGuard:
    """Runs the gate against the baseline, and rebuilds the baseline once when the gate VM's image is not the one it
    was built on (spec environment-fingerprint). A second mismatch ends the run ``ESCALATE(infra)`` naming both."""

    def __init__(self, adapter, repo, run, policy, cache, base, tool_versions: str):
        self.adapter, self.repo, self.run, self.policy = adapter, repo, run, policy
        self.cache, self.base, self.tool_versions = cache, base, tool_versions
        self.rebuilt = False

    def gate(self, adapter, repo, run, policy, baseline, patch, n, **kw):
        while True:
            try:
                return run_gate(adapter, repo, run, policy, self.base.outcomes, patch, n,
                                expected_image=getattr(getattr(self.base, "fingerprint", None), "image_identity", None), **kw)
            except ImageMismatch as exc:
                if self.rebuilt:
                    raise GateInfra(f"the sandbox image changed and a rebuilt baseline still does not match: "
                                    f"baseline {exc.recorded}, gate VM {exc.seen}") from exc
                self.rebuilt = True
                forget_intake(run.root, run.rel, n)
                run.log("baseline.image-changed", recorded=exc.recorded, seen=exc.seen)
                self.base = run_baseline(self.adapter, self.repo, self.run, self.policy, runnable_checks(self.policy),
                                         self.cache, tool_versions=self.tool_versions, refresh=True)


def execute(run, policy, task: str, may_change: tuple[str, ...], repo: Path, store_root: Path, *,
            adapter=None, budget_usd: float | None = None) -> LoopOutcome:
    """Run everything after policy loading. Never raises for an infrastructure fault; returns ``infra``."""
    adapter = adapter or SbxAdapter(SubprocessRunner(), on_event=run.log)
    try:
        require(adapter)
        cache, versions = BaselineCache(store_root), adapter.tool_version()
        base = run_baseline(adapter, repo, run, policy, runnable_checks(policy), cache, tool_versions=versions)
        guard = _ImageGuard(adapter, repo, run, policy, cache, base, versions)
        briefing = build_briefing(repo, run.base_sha, task)
        with model_injector(runlog=run) as inj:
            with writer_vm(adapter, run, policy, inj, repo) as vm:
                outcome = run_loop(adapter, repo, run, policy, base.outcomes, inj, vm, briefing,
                                   limits=limits_for(policy, budget_usd), task_may_change=may_change,
                                   ensure_vm=ensure_ready, gate=guard.gate)
                _record_network(adapter, run, vm)
                return outcome
    except HostsNotApproved as exc:
        return LoopOutcome(OUTCOME_ESCALATE, "host-not-approved", exc.reason, None, 0, (f"0: {exc.reason}",))
    except RecipeError as exc:
        return LoopOutcome(OUTCOME_ESCALATE, "bad-policy", exc.reason, None, 0, (f"0: {exc.reason}",))
    except BaselineUnstable as exc:
        return LoopOutcome(OUTCOME_ESCALATE, "unstable-check", exc.reason, None, 0, (f"0: {exc.reason}",))
    except (SandboxError, BaselineInfra, CredentialError) as exc:     # InjectorUnreachable is a SandboxError
        return _infra(f"{type(exc).__name__}: {exc}")
