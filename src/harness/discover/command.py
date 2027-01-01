"""``harness init --discover`` (spec init-discover): the deterministic pass, the optional model pass, the output.

Reads the base commit, proposes checks the repo already declares, proves them with the real baseline in a VM when
the machine is ready, and prints a proposal a human commits. ``--write`` creates files in the working tree and never
runs git. A proposal that fails its own validation is never shown or written.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TextIO

from .. import init_cmd, runstore
from ..budget import BudgetError, resolve_budget, usd
from ..hosts import load_catalog
from ..doctor import format_lines, machine_layer, repo_layer
from ..repo_scan import RepoFacts, printable, scan
from ..sandbox.setup import SetupContext, Status
from . import guards, proof as proof_mod, proposal
from .classify import Classification, classify
from .proposal import COMMENTED, DROPPED, LIVE, ProposalError, ProposedCheck
from .sources import Sources, read_sources

DEFAULT_BUDGET_USD = 1.0
TASK = "harness init --discover"
EXIT_OK, EXIT_NONE, EXIT_ERROR = 0, 1, 2


@dataclass
class ModelResult:
    """What the model pass hands back. ``checks`` None means: fall back to the deterministic proposal."""
    checks: list[ProposedCheck] | None = None
    install: str | None = None
    registries: tuple[str, ...] = ()
    agents_text: str | None = None
    cost_usd: float | None = None
    notes: list[str] = field(default_factory=list)
    proof: proof_mod.Proof | None = None


def candidate_checks(cls: Classification) -> list[ProposedCheck]:
    out = []
    for c in cls.candidates:
        flags = guards.exclusion_flags(c.run)
        out.append(ProposedCheck(
            c.id, c.run, c.junit, None, f"{c.source}, {c.where}", proposal.PER_TEST if c.junit else proposal.EXIT_ONLY,
            warnings=[f"WARNING: this command skips tests ({', '.join(flags)}); confirm this is intended"] if flags else []))
    return out


def _deterministic(facts: RepoFacts, src: Sources) -> tuple[list[ProposedCheck], Classification]:
    cls = classify(src)
    checks = candidate_checks(cls)
    for c in checks[:]:
        if guards.is_trivial(c.run):
            checks.remove(c)
    return checks[:guards.MAX_CHECKS], cls


def _refuse(facts: RepoFacts, root: Path) -> list[str]:
    if not facts.has_commit:
        return [f"no usable repository: {facts.error}. Run `git init` and make a commit first."]
    if facts.policy.kind in ("declared", "invalid") or init_cmd._exists(root, init_cmd.POLICY_FILE):
        return [f"{init_cmd.POLICY_FILE} already exists; discovery never overwrites it. Run `harness doctor` to see "
                "what it needs."]
    if "pyproject.toml" not in facts.manifests:
        return ["discovery supports Python projects with uv only; no pyproject.toml was found at the commit"]
    if not facts.has_uv_lock:
        return ["pyproject.toml has no uv.lock at the commit: run `uv lock` and commit uv.lock, then run again"]
    return []


def _summary(out: TextIO, checks: list[ProposedCheck], cost: str, run_folder) -> None:
    out.write("\nsummary:\n")
    width = max([len(c.id) for c in checks] + [5])
    for c in checks:
        tag = {LIVE: "live", COMMENTED: "commented out", DROPPED: "dropped"}[c.state]
        out.write(f"  {printable(c.id, 40):<{width}}  {tag:<13}  {printable(c.source, 70)}  "
                  f"{printable(c.baseline, 100) or 'baseline not run'}\n")
    out.write(f"cost: {cost}\n")
    if run_folder is not None:
        out.write(f"run folder: {run_folder.path}\n")


def discover_command(out: TextIO, *, cwd: Path | None = None, write: bool = False, no_model: bool = False,
                     budget: float | None = None, ctx: SetupContext | None = None,
                     scanner: Callable[[Path], RepoFacts] = scan, store_root: Path | None = None,
                     baseline_fn=None, adapter=None, model_fn: Callable | None = None) -> int:
    start = Path(cwd or Path.cwd())
    facts = scanner(start)
    root = facts.root or start
    out.write("harness init --discover\n")
    if facts.has_commit:
        out.write(f"read the commit {facts.base_sha[:12]} (the working tree is not read)\n\n")
        out.write("\n".join(format_lines(repo_layer(facts))) + "\n\n")
    refusals = _refuse(facts, root)
    if refusals:
        for r in refusals:
            out.write(f"no {init_cmd.POLICY_FILE} proposed: {r}\n")
        return EXIT_NONE
    try:
        budget_usd = resolve_budget(DEFAULT_BUDGET_USD if budget is None else budget, None)
    except BudgetError as exc:
        out.write(f"error: --budget: {exc}\n")
        return EXIT_ERROR

    src = read_sources(root, facts.base_sha)
    checks, cls = _deterministic(facts, src)
    notes = list(src.notes)
    for n in notes:
        out.write(f"note: {printable(n, 300)}\n")
    if facts.uncommitted:
        out.write("note: discovery read the committed versions; these differ in your working tree: "
                  + ", ".join(p for _, p in facts.uncommitted) + "\n")
    out.write(f"found {len(cls.candidates)} candidate check(s) in {len(src.files)} source file(s); "
              f"{len(cls.not_proposed)} item(s) not proposed\n")

    ctx = ctx or SetupContext()
    machine = machine_layer(ctx)
    failing = [l for l in machine if l.result.status is Status.FAIL]
    if failing and not no_model:
        out.write(f"stopped before any VM was created: `{failing[0].name}` fails: {failing[0].result.message}\n"
                  f"fix: {failing[0].result.hint or 'run `harness setup`'}\n"
                  "run with --no-model for a proposal that needs no VM and no model.\n")
        return EXIT_NONE

    store = Path(store_root or runstore.store_root())
    run = None
    install, registries = guards.DEFAULT_INSTALL, guards.DEFAULT_REGISTRIES
    model_used = False
    cost: float | None = None
    agents = None
    try:
        needs_vm = bool(checks) or not no_model
        if needs_vm and not failing:
            run = runstore.start_run(store, TASK, facts.base_sha, root)
            if adapter is None:
                from ..sandbox.sbx import SbxAdapter
                adapter = SbxAdapter(ctx.runner, sbx=ctx.sbx, on_event=run.log)
        elif failing:
            notes.append(f"baseline not run: `{failing[0].name}` fails, so a VM would not help")
            out.write(f"note: {notes[-1]}\n")
        result = None
        if not no_model:
            if model_fn is None:
                from .model import run_model_pass as model_fn
            out.write("running the model pass (this takes a few minutes)...\n")
            result = model_fn(adapter=adapter, repo=root, run=run, facts=facts, sources=src, cls=cls,
                              checks=checks, budget_usd=budget_usd, store_root=store, baseline_fn=baseline_fn,
                              ctx=ctx)
            cost = result.cost_usd
            notes += result.notes
            if result.checks is not None:
                model_used = True
                checks, install, registries, agents = result.checks, result.install, result.registries, result.agents_text
            else:
                result = None
        if result is None and run is not None and checks:
            try:
                from ..gate.baseline import run_baseline
                p = proof_mod.prove(checks, install=install, registries=registries, adapter=adapter, repo=root,
                                    run=run, store_root=store, tool_versions=adapter.tool_version(),
                                    baseline_fn=baseline_fn or run_baseline)
            except Exception as exc:                          # noqa: BLE001 - a VM problem must not lose the proposal
                notes.append(f"baseline not run: {type(exc).__name__}: {printable(exc, 200)}")
                out.write(f"note: {notes[-1]}\n")
            else:
                if p.stop:
                    notes.append(f"baseline did not run: {p.stop}")
                    out.write(f"note: {notes[-1]}\n")
                proof_mod.apply(checks, p)
        catalog = load_catalog(store)
        registries, host_notes = guards.filter_hosts(tuple(registries), catalog)     # a proposal carries approved hosts only
        for n in host_notes:
            if n not in notes:
                notes.append(n)
                out.write(f"note: {printable(n, 600)}\n")
        text = proposal.render(checks, install=install if any(c.state == LIVE for c in checks) else None,
                               registries=registries if any(c.state == LIVE for c in checks) else (),
                               not_proposed=cls.not_proposed, notes=notes, sha=facts.base_sha, model=model_used)
        try:
            proposal.validate(text, src.texts, catalog)
        except ProposalError as exc:
            out.write(f"internal error: {printable(exc, 400)}\nnothing was proposed or written.\n")
            return EXIT_ERROR
    finally:
        if run is not None:
            _end_run(run, checks, notes)

    live = [c for c in checks if c.state == LIVE]
    files: dict[str, str] = {}
    if live:
        files[init_cmd.POLICY_FILE] = text
    kept = []
    if facts.has_agents_md or init_cmd._exists(root, init_cmd.AGENTS_FILE):
        kept.append(f"{init_cmd.AGENTS_FILE} already exists; kept as it is.")
    elif live:
        files[init_cmd.AGENTS_FILE] = _agents(facts, live, agents)
    for k in kept:
        out.write(f"kept: {k}\n")
    for name, body in files.items():
        out.write("\n".join(init_cmd._block(f"proposed {name}", body)) + "\n")
    _summary(out, checks, "no model used ($0)" if no_model else usd(cost),
             run)
    if not live:
        out.write(f"no {init_cmd.POLICY_FILE} proposed: no live check.\n")
        for n in cls.not_proposed:
            out.write(f"  not proposed: {printable(n.source, 80)}, {printable(n.where, 100)}: "
                      f"{printable(n.text, 100)} {printable(n.reason, 200)}\n")
        return EXIT_NONE
    if write:
        written, problems = init_cmd.write_files(root, files)
        for name in written:
            out.write(f"wrote {name}\n")
        for problem in problems:
            out.write(f"not written: {problem}\n")
        files = {k: v for k, v in files.items() if k in written}
    if files:
        out.write("\nnext:\n")
        step = 1
        if not write:
            out.write(f"  {step}. run `harness init --discover --write` to create the file(s), or copy the text above\n")
            step += 1
        out.write(f"  {step}. review them; the harness reads policy from the commit, so commit them:\n")
        for c in init_cmd.commit_commands(list(files)):
            out.write(f"       {c}\n")
        out.write(f"  {step + 1}. `harness doctor --baseline` proves the install and checks again\n")
    return EXIT_OK


def _agents(facts: RepoFacts, live: list[ProposedCheck], model_text: str | None) -> str:
    if model_text is not None:
        if model_text.lstrip().startswith("<!--"):
            return model_text
        return (f"<!-- Proposed by `harness init --discover` from the commit {facts.base_sha[:12]}, for review. -->\n\n"
                + model_text)
    return init_cmd.agents_text(facts, [c.run for c in live])


def _end_run(run, checks: list[ProposedCheck], notes: list[str]) -> None:
    from ..runstore import OUTCOME_DIAGNOSED, ReportCheck, ReportData
    lines = [f"{c.state.upper()} check {c.id}: {c.source}" + (f"; {c.baseline}" if c.baseline else "") for c in checks]
    run.end(ReportData(OUTCOME_DIAGNOSED, None, checks=[ReportCheck(c.id, "discovered", c.run) for c in checks],
                       notes=[*lines, *notes]))
