"""The baseline: the policy's checks on the base commit, cached by what can change them (design D8).

Key: base SHA, policy hash, install command, hidden-checks hash and tool versions. A baseline that
is infra (a missing report, a failed install, a dead or timed-out run) is never cached.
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
from ..verdict.types import CheckOutcome, Evidence, GateStatus, RunState, from_jsonable, to_jsonable
from .checks import RunnableCheck, outcomes, run_checks
from .intake import materialize_commit
from .prepare import PrepareSpec, classify_install, prepare

HIDDEN_NONE = "none"          # hidden checks do not exist yet; a fixed value in the key
CACHE_DIR = "baselines"
FORMAT = 1


class BaselineInfra(Exception):
    """The baseline cannot be trusted or built. The run ends ``ESCALATE(infra)``; nothing is cached."""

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

    def key(self) -> str:
        blob = json.dumps({"v": FORMAT, **self.__dict__}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()


def baseline_key(base_sha: str, policy_hash: str, install: str | None, tool_versions: str, *,
                 hidden_hash: str = HIDDEN_NONE, root: str = ".") -> KeyParts:
    return KeyParts(base_sha, policy_hash, install, hidden_hash, tool_versions, root)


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
    parts = baseline_key(run.base_sha, policy.sha256, policy.install, tool_versions, root=policy.root)
    key = parts.key()
    emit = on_event or run.log
    cached = cache.get(parts)
    if cached is not None and set(cached) == {c.spec.id for c in checks}:
        emit("baseline.cached", key=key)
        _store_in_run(run, key, parts, cached)
        return BaselineResult(cached, True, key)

    emit("baseline.started", key=key)
    got = _run_in_vm(adapter, repo, run, policy, checks, emit)
    _refuse_infra(checks, got)
    cache.put(parts, got)
    _store_in_run(run, key, parts, got)
    emit("baseline.ended", key=key, checks=sorted(got))
    return BaselineResult(got, False, key)


def _run_in_vm(adapter, repo, run, policy, checks, emit) -> dict[str, CheckOutcome]:
    spec = PrepareSpec(install=policy.install, root=policy.root, registries=policy.network_registries)
    with tempfile.TemporaryDirectory(prefix="harness-base-") as tmp:
        tree = Path(tmp) / "tree"
        tree.mkdir(mode=0o700)
        materialize_commit(repo, run.base_sha, tree)
        with sandbox_session(adapter, sandbox_name(run.run_id, "baseline")) as handle:
            prep = prepare(adapter, handle, tree, spec)
            verdict = classify_install("baseline", False, prep.install, prep.blocked_hosts)
            if verdict.kind != "ok":
                raise BaselineInfra(f"baseline install failed: {verdict.reason}")
            ran = run_checks(adapter, prep.handle, checks, workdir=spec.workdir, on_event=emit,
                             event="baseline.check")
            return outcomes(ran)


def _refuse_infra(checks: Sequence[RunnableCheck], got: Mapping[str, CheckOutcome]) -> None:
    for c in checks:
        if got[c.spec.id].run_state is RunState.TIMED_OUT:
            raise BaselineInfra(f"{c.spec.id}: timed out at baseline, so there is nothing to compare with")
    verdict = judge(Evidence(tuple(c.spec for c in checks), dict(got), dict(got)))
    if verdict.status is GateStatus.ESCALATE_INFRA:
        raise BaselineInfra(f"baseline is not usable: {verdict.reason}")


def _store_in_run(run: Run, key: str, parts: KeyParts, baseline: Mapping[str, CheckOutcome]) -> None:
    safefs.write_new(run.root, run.rel / "baseline.json", document(key, parts, baseline))
