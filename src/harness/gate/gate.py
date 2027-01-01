"""One gate: a candidate patch against the baseline, in fresh verifier VMs (design D10; spec gate-run).

    capability check -> intake (host) -> VM 1: prepare, run every check -> destroy
        -> S2 ``plan_reruns`` -> VM 2 (fresh, prepared the same way): re-run only those -> destroy
        -> S2 ``judge``

Library functions only; the env-gated integration test is the driver.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from ..policy import Policy
from ..runstore import Run
from ..sandbox.base import SandboxAdapter, SandboxError, require, sandbox_name, sandbox_session
from ..verdict.engine import is_noop_command, judge, plan_reruns
from ..verdict.types import CheckOutcome, Evidence, GateResult
from .checks import RunnableCheck, choose_timeout, outcomes, run_checks
from .intake import IntakeResult, prepare_candidate, store_intake
from ..hosts import HostGate
from ..recipe import RecipeError, build_spec
from .prepare import (blocked_note, blocked_since, classify_install, install_failed_result,
                      install_input_changed, prepare, went_wrong)


class GateInfra(Exception):
    """The gate cannot produce evidence. The run ends ``ESCALATE(infra)`` with this reason."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class GateRun:
    result: GateResult
    intake: IntakeResult
    lockfile_changed: str | None = None
    reran: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    recipe_digest: str | None = None
    image_identity: str | None = None


class ImageMismatch(GateInfra):
    """The gate VM's image is not the one the cached baseline was built on (spec environment-fingerprint)."""

    def __init__(self, recorded: str, seen: str):
        self.recorded, self.seen = recorded, seen
        super().__init__(f"the gate VM runs sandbox image {seen}, but the baseline was built on {recorded}")


def runnable_checks(policy: Policy) -> list[RunnableCheck]:
    return [RunnableCheck(c.spec, c.run) for c in policy.checks]


def run_gate(adapter: SandboxAdapter, repo: Path, run: Run, policy: Policy, baseline: Mapping[str, CheckOutcome],
             patch: bytes, n: int, *, task_may_change: Sequence[str] = (), scanner="auto",
             on_event: Callable[..., None] | None = None, expected_image: str | None = None) -> GateRun:
    """Gate number ``n`` (1-based). Raises :class:`GateInfra`, ``PatchRejected`` or ``CapabilityError`` for infra."""
    emit = on_event or run.log
    checks = runnable_checks(policy)
    missing = [c.spec.id for c in checks if c.spec.id not in baseline]
    if missing:
        raise ValueError(f"baseline has no entry for: {', '.join(missing)}")
    require(adapter)                                          # before anything is created
    emit("gate.started", n=n)

    may_change = tuple(dict.fromkeys((*policy.may_change, *task_may_change)))
    with prepare_candidate(repo, run.base_sha, patch, protected=policy.protected, generated=policy.generated,
                           may_change=may_change, scanner=scanner,
                           locked=((policy.recipe.setup,) if policy.recipe.setup else ())) as cand:
        store_intake(run.root, run.rel, n, patch, cand.result)
        lock = install_input_changed(cand.result.changes, policy.root, policy.recipe.window_inputs)
        try:
            spec = build_spec(policy, repo, run.base_sha, hosts=HostGate.for_run(run))      # the base commit's recipe, whatever the candidate holds
        except RecipeError as exc:
            raise GateInfra(f"the recipe cannot be used: {exc.reason}") from exc
        info = _Info(expected_image)
        timeouts = {c.spec.id: choose_timeout(baseline[c.spec.id].duration) for c in checks}

        with tempfile.TemporaryDirectory(prefix="harness-gate-") as tmp:
            tree = Path(tmp) / "tree"
            tree.mkdir(mode=0o700)
            cand.materialize(tree)

            first = _in_fresh_vm(adapter, run, "verifier", n, tree, spec, checks, timeouts, lock, emit, info=info)
            if isinstance(first, GateResult):                 # a retryable install failure: red without judge
                emit("gate.ended", n=n, status=first.status.value)
                return GateRun(first, cand.result, lock, notes=(*_notes(policy), *info.notes),
                               recipe_digest=spec.digest, image_identity=info.image)
            evidence = Evidence(tuple(c.spec for c in checks), dict(baseline), first,
                                secrets=cand.result.secrets,
                                noop_checks=tuple(c.spec.id for c in checks if is_noop_command(c.command)))
            again = plan_reruns(evidence)
            rerun: dict[str, CheckOutcome] = {}
            if again:
                wanted = [c for c in checks if c.spec.id in again]
                got = _in_fresh_vm(adapter, run, "verifier-rerun", n, tree, spec, wanted, timeouts, lock, emit,
                                   rerun=True, info=info)
                assert not isinstance(got, GateResult)
                rerun = got
        result = judge(evidence, rerun)
        emit("gate.ended", n=n, status=result.status.value, reran=list(again))
        return GateRun(result, cand.result, lock, tuple(again), (*_notes(policy), *info.notes),
                       recipe_digest=spec.digest, image_identity=info.image)


def _notes(policy: Policy) -> tuple[str, ...]:
    if any(c.run_subset for c in policy.checks):
        return ("old-tests check skipped: run_subset is not wired in this version",)
    return ()


class _Info:
    """What the gate's VMs told: the image they ran on, and notes (never a verdict)."""

    def __init__(self, expected_image: str | None = None):
        self.expected = expected_image
        self.image: str | None = None
        self.notes: list[str] = []


def _in_fresh_vm(adapter, run, role, n, tree, spec, checks, timeouts, lock, emit, *, rerun=False, info=None):
    """Create a VM, prepare it, run ``checks``, destroy it. Returns outcomes, or a red ``GateResult``."""
    info = info or _Info()
    name = sandbox_name(run.run_id, role, n)
    with sandbox_session(adapter, name) as handle:
        try:
            prep = prepare(adapter, handle, tree, spec, emit=emit)
        except SandboxError as exc:
            raise GateInfra(f"could not prepare {name}: {exc}") from exc
        info.image = prep.image_identity or info.image
        emit("gate.vm", name=name, recipe_digest=spec.digest, image_identity=prep.image_identity)
        if info.expected and prep.image_identity and prep.image_identity != info.expected:
            raise ImageMismatch(info.expected, prep.image_identity)
        verdict = classify_install("gate", lock is not None and not rerun, prep.install, prep.blocked_hosts)
        if verdict.kind == "infra":
            raise GateInfra(f"gate install failed: {verdict.reason}")
        if verdict.kind == "retryable":
            return install_failed_result(verdict.reason)
        ran = run_checks(adapter, prep.handle, checks, workdir=spec.workdir, timeouts=timeouts, on_event=emit)
        got = outcomes(ran)
        tried = blocked_since(adapter, prep.handle, prep.log_mark)
        if tried:
            info.notes.extend(blocked_note(cid, tried) for cid, o in got.items() if went_wrong(o))
        return got
