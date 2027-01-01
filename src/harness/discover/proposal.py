"""The proposal text: header, one comment per check, commented-out checks, the not-proposed list (design D8).

The file is rendered by the host from structured data, so every comment is host-made (the model's own comment, if
any, is quoted through ``printable``). Before use, the text is parsed back with the real policy parser and guards.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from .. import policy as policy_mod
from ..repo_scan import printable
from . import guards
from .classify import NotProposed

LIVE, COMMENTED, DROPPED = "live", "commented", "dropped"
_PLAIN_RE = re.compile(r"^[A-Za-z0-9_./$=][A-Za-z0-9_./$=,@%+ -]*$")
EXIT_ONLY = "exit code only (a run can at best end PASS-WITH-FINDINGS for this check)"
PER_TEST = "per-test (junit report)"


class ProposalError(Exception):
    """A proposal failed its own validation: a bug or a bad model output."""


@dataclass
class ProposedCheck:
    id: str
    run: str
    junit: str | None = None
    coverage: str | None = None
    source: str = "the model pass"
    evidence: str = ""
    comment: str = ""                                   # the model's own comment, printable and short
    warnings: list[str] = field(default_factory=list)
    baseline: str = ""
    state: str = LIVE
    reason: str = ""                                    # why commented out or dropped

    def evidence_text(self) -> str:
        return self.evidence or (PER_TEST if self.junit else EXIT_ONLY)


_RESERVED = frozenset({"true", "false", "yes", "no", "on", "off", "null", "~", "y", "n"})


def _scalar(text: str) -> str:
    if text.lower() in _RESERVED or re.fullmatch(r"[-+]?[0-9._]+(e[-+]?[0-9]+)?", text, re.I):
        return json.dumps(text)
    if _PLAIN_RE.match(text) and ": " not in text and " #" not in text and not text.endswith((":", " ")):
        return text
    return json.dumps(text, ensure_ascii=False)


def _reports(c: ProposedCheck) -> str | None:
    parts = [f"{k}: {_scalar(v)}" for k, v in (("junit", c.junit), ("coverage", c.coverage)) if v]
    return "{" + ", ".join(parts) + "}" if parts else None


def render(checks: Sequence[ProposedCheck], *, install: str | None, registries: Sequence[str],
           not_proposed: Sequence[NotProposed] = (), notes: Sequence[str] = (), sha: str, model: bool = False) -> str:
    how = "from the repo's own files and a model pass" if model else "from the repo's own files (no model)"
    lines = [f"# Proposed by `harness init --discover` from the commit {sha[:12]}, {how}.",
             "# Review it, then commit it: a run reads this file from the commit, never from the working tree.",
             "checks:"]
    live = [c for c in checks if c.state == LIVE]
    if not live:
        lines[-1] = "checks: []"
    for c in checks:
        if c.state == DROPPED:
            continue
        p = "  # " if c.state == COMMENTED else "  "
        head = "NOT ENABLED " if c.state == COMMENTED else ""
        lines.append(f"  # {head}`{printable(c.id, 40)}`: from {printable(c.source, 160)}. "
                     f"Evidence: {c.evidence_text()}.")
        if c.comment:
            lines.append(f"  # {printable(c.comment, 200)}")
        if c.state == COMMENTED:
            lines.append(f"  # Reason: {printable(c.reason, 300)}")
        if c.baseline:
            lines.append(f"  # Baseline: {printable(c.baseline, 300)}")
        lines += [f"  # {printable(w, 200)}" for w in c.warnings]
        lines.append(f"{p}- id: {_scalar(c.id)}")
        lines.append(f"{p}  run: {_scalar(c.run)}")
        if (rep := _reports(c)):
            lines.append(f"{p}  reports: {rep}")
    if install:
        lines += ["# Runs once, with the network open only for the hosts below; the VM has no network afterwards.",
                  f"install: {_scalar(install)}"]
    if registries:
        lines += ["network:", f"  registries: [{', '.join(_scalar(r) for r in registries)}]"]
    extra = [c for c in checks if c.state == DROPPED]
    if extra or not_proposed or notes:
        lines.append("# Not proposed:")
        lines += [f"#   - {printable(c.id, 40)}: {printable(c.reason, 200)}" for c in extra]
        for n in not_proposed:
            what = f" `{printable(n.text, 100)}`" if n.text else ""
            lines.append(f"#   - {printable(n.source, 80)}, {printable(n.where, 100)}:{what} {printable(n.reason, 200)}")
        lines += [f"#   - note: {printable(n, 240)}" for n in notes]
    return "\n".join(lines) + "\n"


def validate(text: str, sources_text: Mapping[str, str], catalog) -> policy_mod.Policy:
    """Parse the text with the real parser and apply the guards. Raises :class:`ProposalError`."""
    raw = text.encode("utf-8")
    try:
        data = policy_mod.parse_yaml(raw)
    except policy_mod.PolicyYAMLError as exc:
        raise ProposalError(f"the proposal is not valid YAML: {exc}") from exc
    policy, errors = policy_mod.validate_policy(data, policy_mod.policy_hash(raw), ())
    if errors or policy is None:
        raise ProposalError(f"the proposal does not validate: {'; '.join(errors)}")
    g = guards.guard(data, sources_text, catalog)
    if g.errors:
        raise ProposalError("; ".join(g.errors))
    return policy
