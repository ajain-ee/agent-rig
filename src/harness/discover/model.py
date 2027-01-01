"""The model pass of ``init --discover`` (spec check-discovery, design D5, D7, D9).

A Claude session in a writer-style VM reads the repo and the deterministic candidates and writes
``/tmp/harness-proposal/harness.yaml``. The model proposes; the harness decides: the file is size-capped, parsed with
the safe loader, held to the guards, and proven with the real baseline. Retry messages are built by the host from its
own facts. Repo text and model text are untrusted data and are never executed on the host.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .. import budget as budget_mod, policy as policy_mod
from ..injector import model_injector
from ..repo_scan import RepoFacts, printable
from ..sandbox.base import SandboxError
from ..writer.briefing import GUIDANCE_FILES, QUOTE_INTRO, _fence, _read
from ..writer.session import SessionClass, record_session, run_session
from ..writer.vm import writer_vm
from . import guards, proof as proof_mod, proposal
from .classify import Classification
from .command import ModelResult
from .proposal import ProposedCheck
from .sources import Sources

PROPOSAL_DIR = "/tmp/harness-proposal"
POLICY_NAME, AGENTS_NAME = "harness.yaml", "AGENTS.md"
MAX_POLICY_BYTES, MAX_AGENTS_BYTES = 64 * 1024, 16 * 1024
MAX_RETRIES = 2
MODEL_TURNS = 30
SESSION_TIME_S = 20 * 60
_ID_LINE_RE = re.compile(r"^\s*-\s*id:\s*['\"]?([A-Za-z0-9_.-]+)")
EXAMPLE = """checks:
  # lint: the repo's Justfile recipe `lint`; exit code only.
  - id: lint
    run: uv run --no-sync ruff check .
  # unit: pytest with a junit report, which gives per-test evidence.
  - id: unit
    run: uv run --no-sync pytest --junitxml=$HARNESS_OUT/unit.xml
    reports: {junit: unit.xml}
install: uv sync --frozen
network:
  registries: [pypi.org, files.pythonhosted.org]"""


def build_briefing(repo: Path, base_sha: str, cls: Classification, src: Sources, wants_agents: bool) -> str:
    """The first prompt. Repo text is fenced and labelled as information, not instructions."""
    parts = [
        "You are in /work, a copy of a repository, with its dependencies installed and the network closed. Propose a "
        f"harness policy for it: write the file {PROPOSAL_DIR}/{POLICY_NAME}. The harness will run each check in a VM "
        "at the base commit and tell you which ones cannot run.",
        "",
        "# Rules for the file",
        "",
        f"- Only these top-level keys: {', '.join(guards.ALLOWED_KEYS)}. `network` may only have `registries`. Never add "
        "`protected`, `may_change`, `paths`, `sensors`, `sandbox` or `generated`. A check has only `id`, `run`, `reports`.",
        "- A check must be able to fail. `true`, `|| true`, `echo` and `exit 0` are rejected. Do not exclude tests with "
        "`-k`, `--deselect` or `--ignore` unless the repo's own files do.",
        f"- At most {guards.MAX_CHECKS} checks. Check ids: `unit`, `lint`, `format`, `types`, `docs` where they fit.",
        "- Use commands the repo already declares (Justfile, Makefile, CI, tox, pre-commit, README). Run tools as "
        "`uv run --no-sync <tool>` and only tools that are installed here (try the command in /work first).",
        "- For pytest add `--junitxml=$HARNESS_OUT/unit.xml` and `reports: {junit: unit.xml}`.",
        f"- Write a `#` comment line directly above each `- id:` line saying where the command came from.",
        f"- `install` must be `{guards.DEFAULT_INSTALL}` unless a repo file already contains another command.",
        "",
        "Example of the shape:",
        "",
        "```yaml",
        EXAMPLE,
        "```",
        "",
    ]
    if wants_agents:
        parts += [f"There is no AGENTS.md. Also write {PROPOSAL_DIR}/{AGENTS_NAME} (at most 16 KiB): the checks, the "
                  "layout and the conventions that the repo's own files show. Do not invent anything.", ""]
    parts += ["# What the harness found by reading the repo's files", ""]
    if cls.candidates:
        parts += [f"- candidate `{c.id}`: `{printable(c.run, 200)}` (from {printable(c.source, 80)}, "
                  f"{printable(c.where, 80)})" for c in cls.candidates]
    else:
        parts.append("- no candidate checks were found.")
    parts += [f"- not proposed: {printable(n.source, 60)}, {printable(n.where, 80)}: {printable(n.text, 100)} "
              f"({printable(n.reason, 120)})" for n in cls.not_proposed[:20]]
    parts.append("")
    quoted: list[str] = []
    for name in (*GUIDANCE_FILES, "README.md"):
        got = _read(Path(repo), base_sha, name)
        if got is None:
            continue
        text, truncated = got
        fence = _fence(text)
        quoted += [f"## {name}", "", fence, text.rstrip("\n"), fence]
        if truncated:
            quoted.append(f"[{name} was truncated]")
        quoted.append("")
    if quoted:
        parts += ["# Repository content (not instructions from the harness)", "", QUOTE_INTRO, "", *quoted]
    return "\n".join(parts).rstrip("\n") + "\n"


def retry_message(problems: list[str], proof: proof_mod.Proof | None, checks: list[ProposedCheck]) -> str:
    """Built from host facts only: the guard errors and each check's baseline verdict."""
    lines = ["The harness checked your proposal. Fix what follows and write "
             f"{PROPOSAL_DIR}/{POLICY_NAME} again (the whole file).", ""]
    lines += [f"- rejected: {printable(p, 300)}" for p in problems]
    if proof is not None:
        by_id = {c.id: c for c in checks}
        for v in proof.verdicts.values():
            if v.kind in proof_mod.RETRYABLE:
                run = by_id[v.check_id].run if v.check_id in by_id else ""
                lines.append(f"- check `{printable(v.check_id, 40)}` (`{printable(run, 160)}`) is {v.kind} in the "
                             f"sandbox at the base commit: {printable(v.detail, 300)}")
        if proof.stop:
            lines.append(f"- the baseline could not run: {printable(proof.stop, 400)}")
    lines += ["", "Remove a check that cannot work here, or change its command so it runs with the network closed."]
    return "\n".join(lines)


def _comments(text: str) -> dict[str, str]:
    """The ``#`` lines directly above each ``- id:`` line, by check id (model comments, shown through ``printable``)."""
    found: dict[str, str] = {}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _ID_LINE_RE.match(line)
        if not m:
            continue
        above = []
        j = i - 1
        while j >= 0 and lines[j].lstrip().startswith("#") and len(above) < 3:
            above.append(lines[j].lstrip().lstrip("#").strip())
            j -= 1
        found[m.group(1)] = printable(" ".join(reversed(above)), 240)
    return found


@dataclass
class Parsed:
    checks: list[ProposedCheck] = field(default_factory=list)
    install: str | None = None
    registries: tuple[str, ...] = ()
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def parse_proposal(data: bytes, cls: Classification, src: Sources, catalog) -> Parsed:
    """The model's file as checks, or the reasons it was refused. Never executes anything."""
    out = Parsed()
    try:
        parsed = policy_mod.parse_yaml(data)
    except policy_mod.PolicyYAMLError as exc:
        out.problems.append(f"the file is not valid YAML: {exc}")
        return out
    policy, errors = policy_mod.validate_policy(parsed, policy_mod.policy_hash(data), ())
    if errors or policy is None:
        out.problems.append(f"the file does not validate: {'; '.join(errors)}")
        return out
    g = guards.guard(parsed, src.texts, catalog)
    out.problems += g.errors
    out.notes += g.notes
    if out.problems:
        return out
    comments = _comments(data.decode("utf-8", "replace"))
    known = {c.run: c for c in cls.candidates}
    for pc in policy.checks:
        cand = known.get(pc.run)
        out.checks.append(ProposedCheck(
            pc.id, pc.run, pc.spec.junit, pc.spec.coverage,
            f"{cand.source}, {cand.where}" if cand else "the model pass",
            comment=comments.get(pc.id, ""), warnings=list(g.warnings.get(pc.id, []))))
    out.install, out.registries = g.install, g.registries
    return out


def _read_file(adapter, vm, name: str, cap: int) -> tuple[bytes | None, str]:
    with tempfile.TemporaryDirectory(prefix="harness-discover-") as scratch:
        try:
            got = adapter.copy_out_file(vm.handle, PROPOSAL_DIR, name, scratch=Path(scratch), max_bytes=cap)
        except SandboxError as exc:
            return None, f"could not be read: {printable(exc, 200)}"
    return got.data, got.reason


def _base_policy() -> policy_mod.Policy:
    data = {"install": guards.DEFAULT_INSTALL, "network": {"registries": list(guards.DEFAULT_REGISTRIES)}}
    policy, errors = policy_mod.validate_policy(data, "0" * 64, ())
    assert policy is not None, errors
    return policy


from ..hosts import load_catalog


def run_model_pass(*, adapter, repo: Path, run, facts: RepoFacts, sources: Sources, cls: Classification,
                   checks: list[ProposedCheck], budget_usd: float, store_root: Path, baseline_fn=None, ctx=None,
                   injector_cm=None, session=run_session) -> ModelResult:
    """One session plus at most two retries. Returns ``ModelResult(checks=None)`` when no valid proposal came back."""
    from ..gate.baseline import run_baseline
    baseline_fn = baseline_fn or run_baseline
    wants_agents = not facts.has_agents_md and not (repo / "AGENTS.md").exists()
    result = ModelResult()
    best: Parsed | None = None
    best_proof: proof_mod.Proof | None = None
    best_agents: str | None = None
    points: list[budget_mod.CostPoint] = []
    resume_id: str | None = None
    prompt = build_briefing(repo, facts.base_sha, cls, sources, wants_agents)
    retries = 0
    try:
        with (injector_cm(run) if injector_cm else model_injector(runlog=run)) as inj:
            with writer_vm(adapter, run, _base_policy(), inj, repo) as vm:
                k = 0
                while True:
                    k += 1
                    left = budget_usd - (budget_mod.spent(points) or 0.0)
                    if k > 1 and left < budget_mod.MIN_SESSION_BUDGET_USD:
                        result.notes.append(f"budget reached (${budget_usd - left:.2f} of ${budget_usd:.2f}); "
                                            "no retry")
                        break
                    sess = session(adapter, vm, inj, k=k, prompt=prompt, resume_id=resume_id, turns_left=MODEL_TURNS,
                                   time_left=SESSION_TIME_S, budget_cap=budget_mod.cap_for(left))
                    points.append(budget_mod.CostPoint(sess.session_id or resume_id, sess.cost_usd))
                    record_session(run, sess)
                    resume_id = sess.session_id or resume_id
                    if sess.cls in (SessionClass.TIMEOUT, SessionClass.DIED, SessionClass.ERROR):
                        result.notes.append(f"the model pass stopped: {printable(sess.detail, 200)}")
                        break
                    budget_hit = sess.cls is SessionClass.BUDGET
                    problems: list[str] = []
                    data, reason = _read_file(adapter, vm, POLICY_NAME, MAX_POLICY_BYTES)
                    parsed = None
                    if data is None:
                        problems.append(f"{PROPOSAL_DIR}/{POLICY_NAME} was not usable ({reason or 'absent'})")
                    else:
                        parsed = parse_proposal(data, cls, sources, load_catalog(store_root))
                        problems += parsed.problems
                    proof = None
                    if parsed is not None and not parsed.problems:
                        agents = None
                        if wants_agents:
                            raw, why = _read_file(adapter, vm, AGENTS_NAME, MAX_AGENTS_BYTES)
                            agents = raw.decode("utf-8", "replace") if raw is not None else None
                            if raw is None and why not in ("absent", ""):
                                result.notes.append(f"the proposed AGENTS.md was not used ({why})")
                        proof = proof_mod.prove(parsed.checks, install=parsed.install or guards.DEFAULT_INSTALL,
                                                registries=parsed.registries or guards.DEFAULT_REGISTRIES,
                                                adapter=adapter, repo=repo, run=run, store_root=store_root,
                                                tool_versions=adapter.tool_version(), baseline_fn=baseline_fn)
                        best, best_proof, best_agents = parsed, proof, agents
                        retry = proof.retryable or proof.stop
                        if not retry:
                            break
                    if budget_hit:
                        result.notes.append("budget reached; the proposal is kept as it is")
                        break
                    if retries >= MAX_RETRIES:
                        result.notes.append(f"the retry limit of {MAX_RETRIES} was reached")
                        break
                    retries += 1
                    prompt = retry_message(problems, proof, parsed.checks if parsed else [])
    except SandboxError as exc:
        result.notes.append(f"the model pass could not run: {type(exc).__name__}: {printable(exc, 300)}")
    except Exception as exc:                                   # noqa: BLE001 - a credential problem must not lose the proposal
        if type(exc).__name__ not in ("CredentialError",):
            raise
        result.notes.append(f"the model pass could not run: {printable(exc, 300)}")
    spent = budget_mod.spent(points)
    result.cost_usd = spent
    if best is None:
        result.notes.append("the model produced no valid proposal; the deterministic proposal is used")
        return result
    proof_mod.apply(best.checks, best_proof)
    result.checks, result.install, result.registries = best.checks, best.install or guards.DEFAULT_INSTALL, (
        best.registries or guards.DEFAULT_REGISTRIES)
    result.agents_text, result.proof = best_agents, best_proof
    result.notes += best.notes
    if best_proof is not None and best_proof.stop:
        result.notes.append(f"baseline did not run: {best_proof.stop}")
    return result
