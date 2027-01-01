"""The baseline: the policy's checks on the base commit, cached by what can change them (design D8).

Key: base SHA, policy hash, install command, hidden-checks hash, tool versions, the stability settings of every
check and a format version. A baseline that is infra (a missing report, a failed install, a dead or timed-out run)
or unstable (too many tests flip between identical runs) is never cached.

Each check with per-test evidence is run at least twice, each run in a fresh VM, and the baseline keeps the stable
set (ids whose status and counts agree in every run) and the list of unstable ids (design D1 to D3).
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .. import safefs
from ..policy import Policy
from ..runstore import Run
from ..sandbox.base import SandboxAdapter, sandbox_name, sandbox_session
from ..verdict.engine import judge
from ..verdict.stability import needs_more_runs, stable_set, unstable_reason
from ..verdict.types import CheckOutcome, Evidence, GateStatus, RunState, from_jsonable, to_jsonable
from .checks import RunnableCheck, outcomes, run_checks
from .intake import materialize_commit
from .prepare import PrepareSpec, classify_install, prepare

HIDDEN_NONE = "none"          # hidden checks do not exist yet; a fixed value in the key
CACHE_DIR = "baselines"
FORMAT = 2                    # 1: one run per check; 2: stable set and unstable ids


class BaselineInfra(Exception):
    """The baseline cannot be trusted or built. The run ends ``ESCALATE(infra)``; nothing is cached."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class BaselineUnstable(Exception):
    """Too many of a check's baseline tests flip between identical runs. The run ends ``ESCALATE(unstable-check)``."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class KeyParts:
    base_sha: str
    policy_hash: str
    install: str | None
    hidden_hash: str
    tool_versions: str
    root: str = "."
    stability: str = ""

    def key(self) -> str:
        blob = json.dumps({"v": FORMAT, **self.__dict__}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()


def baseline_key(base_sha: str, policy_hash: str, install: str | None, tool_versions: str, *,
                 hidden_hash: str = HIDDEN_NONE, root: str = ".", stability: str = "") -> KeyParts:
    return KeyParts(base_sha, policy_hash, install, hidden_hash, tool_versions, root, stability)


def stability_part(checks: Sequence[RunnableCheck]) -> str:
    """The probe settings of every check, as one stable string for the cache key."""
    return json.dumps({c.spec.id: [c.spec.stability.min_runs, c.spec.stability.max_runs,
                                   c.spec.stability.unstable_threshold] for c in checks},
                      sort_keys=True, separators=(",", ":"))


class BaselineCache:
    """``<root>/baselines/<key>.json``, written atomically through the host file-safety module."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _rel(self, key: str) -> str:
        return f"{CACHE_DIR}/{key}.json"

    def get(self, parts: KeyParts) -> dict[str, CheckOutcome] | None:
        key = parts.key()
        try:
            path = safefs.safe_path(self.root, self._rel(key))
            doc = json.loads(path.read_text())
            if doc.get("format") != FORMAT or doc.get("key") != key:
                return None
            return {cid: from_jsonable(CheckOutcome, raw) for cid, raw in doc["outcomes"].items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None                       # missing, corrupt or refused: rebuild

    def put(self, parts: KeyParts, baseline: Mapping[str, CheckOutcome]) -> Path:
        key = parts.key()
        self.root.mkdir(mode=safefs.DIR_MODE, parents=True, exist_ok=True)
        safefs.make_dir(self.root, CACHE_DIR, exclusive=False)
        tmp_rel = f"{CACHE_DIR}/.{key}.{secrets.token_hex(4)}.tmp"
        safefs.write_new(self.root, tmp_rel, document(key, parts, baseline))
        final = safefs.safe_path(self.root, self._rel(key))
        os.replace(safefs.safe_path(self.root, tmp_rel), final)     # atomic: no partial file is readable
        return final


def document(key: str, parts: KeyParts, baseline: Mapping[str, CheckOutcome]) -> str:
    return json.dumps({"format": FORMAT, "key": key, "parts": parts.__dict__,
                       "outcomes": {cid: to_jsonable(o) for cid, o in baseline.items()}},
                      indent=2, sort_keys=True) + "\n"


@dataclass(frozen=True)
class BaselineResult:
    outcomes: dict[str, CheckOutcome]
    from_cache: bool
    key: str


def run_baseline(adapter: SandboxAdapter, repo: Path, run: Run, policy: Policy, checks: Sequence[RunnableCheck],
                 cache: BaselineCache, *, tool_versions: str,
                 on_event: Callable[..., None] | None = None) -> BaselineResult:
    parts = baseline_key(run.base_sha, policy.sha256, policy.install, tool_versions, root=policy.root,
                         stability=stability_part(checks))
    key = parts.key()
    emit = on_event or run.log
    cached = cache.get(parts)
    if cached is not None and set(cached) == {c.spec.id for c in checks}:
        emit("baseline.cached", key=key)
        _store_in_run(run, key, parts, cached)
        return BaselineResult(cached, True, key)

    emit("baseline.started", key=key)
    got = _run_in_vm(adapter, repo, run, policy, checks, emit)
    cache.put(parts, got)
    _store_in_run(run, key, parts, got)
    emit("baseline.ended", key=key, checks=sorted(got))
    return BaselineResult(got, False, key)


def _run_in_vm(adapter, repo, run, policy, checks, emit) -> dict[str, CheckOutcome]:
    """The adaptive probe: round 1 runs every check; later rounds run only the checks whose runs still disagree."""
    spec = PrepareSpec(install=policy.install, root=policy.root, registries=policy.network_registries)
    runs: dict[str, list[CheckOutcome]] = {c.spec.id: [] for c in checks}
    pending = list(checks)
    with tempfile.TemporaryDirectory(prefix="harness-base-") as tmp:
        tree = Path(tmp) / "tree"
        tree.mkdir(mode=0o700)
        materialize_commit(repo, run.base_sha, tree)
        round_no = 0
        while pending:
            round_no += 1
            role_n = None if round_no == 1 else round_no
            with sandbox_session(adapter, sandbox_name(run.run_id, "baseline", role_n)) as handle:
                prep = prepare(adapter, handle, tree, spec)
                verdict = classify_install("baseline", False, prep.install, prep.blocked_hosts)
                if verdict.kind != "ok":
                    raise BaselineInfra(f"baseline install failed: {verdict.reason}")
                ran = run_checks(adapter, prep.handle, pending, workdir=spec.workdir, on_event=emit,
                                 event="baseline.check")
            got = outcomes(ran)
            _refuse_infra(pending, got)
            for c in pending:
                runs[c.spec.id].append(got[c.spec.id])
            pending = [c for c in pending if _wants_more(runs[c.spec.id], c)]
            if pending:
                emit("baseline.probe", round=round_no + 1, checks=[c.spec.id for c in pending])
    return {c.spec.id: _merge(c, runs[c.spec.id]) for c in checks}


def _wants_more(got: Sequence[CheckOutcome], check: RunnableCheck) -> bool:
    """Only a check with per-test evidence has ids to compare; an exit-code-only check runs once."""
    if any(o.tests is None for o in got):
        return False
    return needs_more_runs([o.tests for o in got], check.spec.stability)  # type: ignore[misc]


def _merge(check: RunnableCheck, got: Sequence[CheckOutcome]) -> CheckOutcome:
    """One baseline outcome from the probe runs: the stable tests, the unstable ids, the longest duration."""
    last = got[-1]
    durations = [o.duration for o in got if o.duration is not None]
    duration = max(durations) if durations else None
    if any(o.tests is None for o in got):
        return CheckOutcome(last.check_id, last.exit_code, last.run_state, duration, None, last.coverage,
                            last.report_error, last.report_missing)
    ss = stable_set([o.tests for o in got])  # type: ignore[misc]
    spec = check.spec
    text = unstable_reason(spec.id, ss.share, ss.unstable, ss.total, spec.stability.unstable_threshold)
    if text:
        raise BaselineUnstable(text)
    return CheckOutcome(last.check_id, last.exit_code, last.run_state, duration, ss.stable, last.coverage,
                        last.report_error, last.report_missing, ss.unstable, len(got))


def _refuse_infra(checks: Sequence[RunnableCheck], got: Mapping[str, CheckOutcome]) -> None:
    for c in checks:
        if got[c.spec.id].run_state is RunState.TIMED_OUT:
            raise BaselineInfra(f"{c.spec.id}: timed out at baseline, so there is nothing to compare with")
    verdict = judge(Evidence(tuple(c.spec for c in checks), dict(got), dict(got)))
    if verdict.status is GateStatus.ESCALATE_INFRA:
        raise BaselineInfra(f"baseline is not usable: {verdict.reason}")


def _store_in_run(run: Run, key: str, parts: KeyParts, baseline: Mapping[str, CheckOutcome]) -> None:
    safefs.write_new(run.root, run.rel / "baseline.json", document(key, parts, baseline))
