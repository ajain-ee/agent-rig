"""``harness doctor``: what is missing before a run (design D3 to D7; spec harness-doctor).

Layers, cheapest first: machine (the cheap checks of ``harness setup``), repo (static and free, from the base
commit through :mod:`repo_scan`), and with ``--baseline`` the real baseline in a VM. Every line is a
:class:`CheckResult` like ``setup``'s, with a fix for each warning or failure. No model tokens are spent and the
repository is never written.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence, TextIO

from .repo_scan import RepoFacts, printable, scan
from .sandbox.setup import REGISTRY, CheckResult, SetupContext, Status, run_checks

# -- what the sandbox image has (design D6; measured 2026-12-30 in a `claude`-image VM, sbx v0.57.0) ----------------
SANDBOX_TOOLS: dict[str, str] = {
    **{t: "present" for t in ("python3", "python", "uv", "pip", "git", "make", "curl", "wget", "docker", "jq",
                              "bash", "sh")},
    **{t: "missing" for t in ("node", "npm", "npx", "yarn", "pnpm", "go", "java", "mvn", "gradle", "cargo", "rustc",
                              "ruby", "gcc", "cc")},
}
_ALIASES = {"mvnw": "mvn", "gradlew": "gradle", "python3.14": "python3", "python3.13": "python3",
            "python3.12": "python3", "pip3": "pip", "dash": "sh", "zsh": "sh"}
_WRAPPERS = frozenset({"env", "time", "exec", "command", "nohup", "nice", "timeout"})
_UV_VALUE_FLAGS = frozenset({"--with", "--python", "-p", "--group", "--extra", "--project", "--directory",
                             "--env-file", "--package", "--with-requirements", "--index"})
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SPLIT_RE = re.compile(r"&&|\|\||;|\||\n")
DOCKER_HOSTS = "registry-1.docker.io, auth.docker.io, production.cloudflare.docker.com, docker.io"


@dataclass(frozen=True)
class Line:
    section: str
    name: str
    result: CheckResult


def _line(section: str, name: str, status: Status, message: str, hint: str = "") -> Line:
    return Line(section, name, CheckResult(status, message, hint))


# -- reading check commands -----------------------------------------------------------------------------------

def command_tools(command: str) -> list[tuple[str, bool]]:
    """``(tool, from_project)`` for each simple command in ``command``.

    Heuristic: splits on ``&&``, ``||``, ``;``, ``|``, drops ``VAR=x`` prefixes and ``env``/``time`` wrappers, looks
    through ``uv run``. A tool reached through ``uv run`` or a ``.venv/bin/`` path comes from the project's own install
    (``from_project`` True) and is not judged against the image.
    """
    found: list[tuple[str, bool]] = []
    for segment in _SPLIT_RE.split(command):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            tokens = segment.split()
        project = False
        while tokens:
            head = tokens[0]
            if _ASSIGN_RE.match(head):
                tokens.pop(0)
            elif head in _WRAPPERS:
                tokens.pop(0)
                while tokens and (tokens[0].startswith("-") or _ASSIGN_RE.match(tokens[0])):
                    tokens.pop(0)
            elif head == "uv" and len(tokens) > 1 and tokens[1] == "run":
                found.append(("uv", False))
                project = True
                tokens = tokens[2:]
                while tokens and tokens[0].startswith("-"):
                    flag = tokens.pop(0)
                    if flag in _UV_VALUE_FLAGS and tokens:
                        tokens.pop(0)
            else:
                break
        if not tokens:
            continue
        exe = tokens[0]
        if "/" in exe:
            if ".venv/bin/" in exe or "/venv/bin/" in exe:
                project = True
            elif exe.startswith("./") or exe.startswith("../"):
                base = exe.rsplit("/", 1)[-1]
                if base not in _ALIASES:
                    continue                          # a script from the repository itself
        name = _ALIASES.get(exe.rsplit("/", 1)[-1], exe.rsplit("/", 1)[-1])
        found.append((name, project))
    return found


# -- repo findings (design D5) -----------------------------------------------------------------------------------

_STATUS_WORDS = {"??": "new", "M": "modified", "A": "added", "D": "deleted", "R": "renamed", "T": "type changed"}


def _git(facts: RepoFacts) -> Line:
    if not facts.has_commit:
        return _line("repo", "git", Status.FAIL, f"no usable repository: {facts.error}",
                     "run `git init` and make a commit, or run this from inside the repository")
    return _line("repo", "git", Status.PASS, f"repository with a commit ({facts.base_sha[:12]})")


def _uncommitted(facts: RepoFacts) -> Line:
    if not facts.uncommitted:
        return _line("repo", "uncommitted", Status.PASS,
                     "no uncommitted edits to the policy, manifests, lock file or AGENTS.md")
    shown = ", ".join(f"{p} ({_STATUS_WORDS.get(s[:1] if s != '??' else s, s)})" for s, p in facts.uncommitted)
    return _line("repo", "uncommitted", Status.WARN, f"not committed: {shown}",
                 "commit them; a run reads the committed files and ignores the working tree")


def _policy(facts: RepoFacts) -> Line:
    load = facts.policy
    if load.kind == "invalid":
        errors = "; ".join(printable(e, 160) for e in load.errors[:5])
        more = f" (+{len(load.errors) - 5} more)" if len(load.errors) > 5 else ""
        return _line("repo", "policy", Status.FAIL, f".harness.yaml is invalid: {errors}{more}",
                     "fix the listed keys (docs/policy-and-run-store-contract.md); a run would end ESCALATE(bad-policy)")
    if load.kind == "declared":
        p = load.policy
        return _line("repo", "policy", Status.PASS, f"declared policy, {len(p.checks)} check(s), sha256 {p.sha256[:12]}")
    return _line("repo", "policy", Status.PASS, "no .harness.yaml at the base commit: checks come from manifests (INFERRED)")


def _checks(facts: RepoFacts) -> Line:
    if facts.policy.kind == "invalid":
        return _line("repo", "checks", Status.SKIP, "skipped: the policy did not pass")
    policy = facts.effective_policy
    if policy is None or not policy.checks:
        return _line("repo", "checks", Status.FAIL, "no checks found: a run would end ESCALATE(no-checks)",
                     "run `harness init` (Python with uv), or write .harness.yaml with a `checks:` list and commit it")
    ids = ", ".join(c.id for c in policy.checks)
    if facts.policy.kind == "declared":
        return _line("repo", "checks", Status.PASS, f"{len(policy.checks)} declared check(s): {ids}")
    message = (f"checks are inferred ({ids}): exit-code evidence only, so a run can at best end PASS-WITH-FINDINGS")
    if any(c.id == "pytest" for c in policy.checks) and facts.has_uv_lock and not facts.pytest_in_lock:
        message += "; uv.lock does not contain pytest, so the install will not provide it and the baseline will fail"
        return _line("repo", "checks", Status.WARN, message,
                     "add pytest to a dependency group, run `uv lock` and commit; or `harness init` after that")
    return _line("repo", "checks", Status.WARN, message,
                 "run `harness init` to propose a .harness.yaml with per-test reports")


def _evidence(facts: RepoFacts) -> Line:
    if facts.policy.kind != "declared":
        return _line("repo", "evidence", Status.SKIP,
                     "inferred checks have no reports (see checks)" if facts.policy.kind == "absent"
                     else "skipped: no declared policy")
    weak = [c for c in facts.policy.policy.checks if c.spec.junit is None]
    if not weak:
        return _line("repo", "evidence", Status.PASS, "every declared check has a junit report")
    first = weak[0].id
    ids = ", ".join(c.id for c in weak)
    return _line("repo", "evidence", Status.WARN,
                 f"no junit report for: {ids}; exit-code evidence only, so a run can at best end PASS-WITH-FINDINGS",
                 f"add `--junitxml=$HARNESS_OUT/{first}.xml` to the check's run command and `reports: {{junit: {first}.xml}}`")


def _stack(facts: RepoFacts) -> Line:
    policy = facts.effective_policy
    if policy is None:
        return _line("repo", "stack", Status.SKIP, "skipped: no checks")
    commands = [(f"check `{c.id}`", c.run) for c in policy.checks]
    if policy.install:
        commands.append(("the install", policy.install))
    missing: list[str] = []
    unknown: list[str] = []
    for where, command in commands:
        for tool, from_project in command_tools(command):
            if from_project:
                continue
            state = SANDBOX_TOOLS.get(tool)
            entry = f"{where} runs `{printable(tool, 40)}`"
            if state == "missing" and entry not in missing:
                missing.append(entry)
            elif state is None and entry not in unknown:
                unknown.append(entry)
    if missing:
        return _line("repo", "stack", Status.FAIL,
                     "the sandbox image does not have the tool: " + "; ".join(missing),
                     "the image has python3, uv, pip, git, make, curl, docker, jq; vendor the tool in the install "
                     "or wait for a bigger image")
    if unknown:
        return _line("repo", "stack", Status.WARN, "not verified in the sandbox image: " + "; ".join(unknown),
                     "run `harness doctor --baseline` to see whether it works")
    return _line("repo", "stack", Status.PASS, "check and install commands use tools the sandbox image has")


def _install(facts: RepoFacts) -> Line:
    policy = facts.effective_policy
    if policy is None:
        return _line("repo", "install", Status.SKIP, "skipped: no checks")
    if not policy.setup_step:
        return _line("repo", "install", Status.PASS, "no install step")
    script = policy.recipe.setup
    what = f"recipe script `{printable(script, 80)}`" if script else f"install `{printable(policy.install, 80)}`"
    if not policy.network_registries:
        return _line("repo", "install", Status.WARN,
                     f"{what} has no network.registries: it runs with the network "
                     "closed, so a package download fails (403) unless the setup works offline",
                     "add `network:` with `registries: [pypi.org, files.pythonhosted.org]` (the hosts your setup needs)")
    detail = f"{what} with the window open for {', '.join(policy.network_registries)}"
    recipe = _recipe_detail(facts, policy)
    if recipe[0]:
        return _line("repo", "install", Status.WARN, f"{detail}; {recipe[1]}",
                     "fix the `recipe.window_inputs` patterns (relative to `root`), or remove the key")
    return _line("repo", "install", Status.PASS, f"{detail}; {recipe[1]}" if recipe[1] else detail)


def _recipe_detail(facts: RepoFacts, policy) -> tuple[bool, str]:
    """(warn, text) for the recipe around the setup step: the inputs, the digest and the prelude version."""
    from .gate.prelude import PRELUDE_VERSION
    from .recipe import RecipeError, read_script, recipe_digest, resolve_inputs
    recipe = policy.recipe
    warn, parts = False, []
    try:
        script = read_script(facts.root, facts.base_sha, recipe.setup) if recipe.setup else None
        found = resolve_inputs(facts.root, facts.base_sha, policy)
    except RecipeError as exc:
        return True, printable(exc.reason, 200)
    empty = [p for p, hits in found.items() if not hits]
    if empty:
        warn = True
        parts.append("window_inputs match no file at the base commit: " + ", ".join(printable(p, 60) for p in empty))
    elif recipe.window_inputs:
        parts.append(f"{sum(len(v) for v in found.values())} window input file(s)")
    parts.append(f"recipe digest {recipe_digest(policy, script)[:12]}, prelude version {PRELUDE_VERSION}")
    return warn, "; ".join(parts)


def _lockfile(facts: RepoFacts) -> Line:
    if "pyproject.toml" not in facts.manifests:
        return _line("repo", "lockfile", Status.SKIP, "no pyproject.toml (not a Python/uv project)")
    if not facts.has_uv_lock:
        return _line("repo", "lockfile", Status.WARN,
                     "pyproject.toml without uv.lock: no install step is inferred, and `uv run` would try to sync "
                     "on a closed network",
                     "run `uv lock` and commit uv.lock")
    return _line("repo", "lockfile", Status.PASS,
                 "uv.lock present" + (", pytest is in it" if facts.pytest_in_lock else ", pytest is not in it"))


def _sources(facts: RepoFacts) -> Line:
    if not facts.sources:
        return _line("repo", "sources", Status.PASS, "no git or path dependency sources found")
    n = facts.extra_counts.get("sources", len(facts.sources))
    shown = "; ".join(facts.sources[:5]) + (f"; ... ({n} in all)" if n > 5 else "")
    return _line("repo", "sources", Status.WARN, f"git or path dependencies: {shown}",
                 "a private repository cannot be cloned in the VM: vendor it under vendor/ (protected) or declare "
                 "the hosts it needs in network.registries")


def _structure(facts: RepoFacts) -> Line:
    parts = []
    if facts.submodules:
        n = facts.extra_counts.get("submodules", len(facts.submodules))
        parts.append(f"{n} submodule(s) ({', '.join(facts.submodules[:3])}) are skipped in the VM tree")
    if facts.symlinks:
        n = facts.extra_counts.get("symlinks", len(facts.symlinks))
        parts.append(f"{n} symlink(s) ({', '.join(facts.symlinks[:3])}) become plain links in the VM tree")
    if not parts:
        return _line("repo", "structure", Status.PASS, "no submodules or symlinks")
    return _line("repo", "structure", Status.WARN, "; ".join(parts),
                 "make sure the checks do not need the skipped content; vendor it if they do")


def _briefing(facts: RepoFacts) -> Line:
    if facts.has_agents_md:
        return _line("repo", "briefing", Status.PASS, "AGENTS.md is present; it is quoted into the agent's briefing")
    return _line("repo", "briefing", Status.WARN, "no AGENTS.md: the agent gets the task and nothing else",
                 "run `harness init` for a skeleton, or write one with the layout, conventions and how to test")


def _docker(facts: RepoFacts) -> Line:
    if not facts.docker_signs:
        return _line("repo", "docker", Status.PASS, "no Docker use found")
    return _line("repo", "docker", Status.PASS,
                 f"Docker use found ({', '.join(facts.docker_signs)}): image pulls in the install need "
                 f"{DOCKER_HOSTS} in network.registries")


def _size(facts: RepoFacts) -> Line | None:
    if not facts.notes and not facts.tree_truncated:
        return None
    return _line("repo", "size", Status.WARN, "; ".join(facts.notes) or "the scan was cut short",
                 "findings above may be incomplete for the skipped parts")


def repo_layer(facts: RepoFacts) -> list[Line]:
    """The repo findings, in order. Without a usable repository only ``git`` is reported."""
    first = _git(facts)
    if not facts.has_commit:
        return [first]
    lines = [first, _uncommitted(facts), _policy(facts), _checks(facts), _evidence(facts), _stack(facts),
             _install(facts), _lockfile(facts), _sources(facts), _structure(facts), _briefing(facts), _docker(facts)]
    size = _size(facts)
    return lines + ([size] if size else [])


# -- host catalog layer (spec host-catalog): files only, no network, no VM -------------------------------------

def catalog_layer(facts: RepoFacts, store_root: Path) -> list[Line]:
    """What the host catalog means for this repository's policy, and the always-open kit hosts."""
    from . import hosts as hosts_mod
    load = hosts_mod.load_catalog(store_root)
    policy = facts.effective_policy if facts.has_commit else None
    needed = tuple(policy.network_registries) if policy is not None and (
        policy.install or policy.recipe.setup) else ()
    lines: list[Line] = []
    path = load.path
    if load.ok:
        lines.append(_line("catalog", "catalog", Status.PASS, f"{path}: {len(load.catalog.entries)} approved host(s)"))
        if hosts_mod.writable_by_others(path):
            lines.append(_line("catalog", "permissions", Status.WARN,
                               f"{path} is writable by group or others: they can change the approved hosts",
                               f"chmod go-w {path}"))
    elif needed:
        state = "is missing" if load.reason == hosts_mod.NO_CATALOG else f"is invalid: {printable(load.detail, 300)}"
        lines.append(_line("catalog", "catalog", Status.WARN, f"{path} {state}: a run would end "
                           "ESCALATE(host-not-approved)", f"the policy owner creates or fixes {path}"))
    else:
        lines.append(_line("catalog", "catalog", Status.PASS,
                           f"{path} not needed: the policy lists no install hosts" if load.reason == hosts_mod.NO_CATALOG
                           else f"{path} present but unused: the policy lists no install hosts"))
    missing = hosts_mod.unapproved(needed, load)
    if missing:
        lines.append(_line("catalog", "hosts", Status.WARN,
                           f"not approved: {', '.join(printable(h, 80) for h in missing)}; a run would end "
                           "ESCALATE(host-not-approved)", f"add to {path}:\n{hosts_mod.snippet(missing, path)}"))
    elif needed:
        lines.append(_line("catalog", "hosts", Status.PASS, f"all {len(needed)} policy host(s) are approved"))
    tenant = [h for h in needed if load.ok and (e := load.catalog.lookup(h)) is not None and e.risk == "multi-tenant"]
    if tenant:
        lines.append(_line("catalog", "multi-tenant", Status.WARN,
                           f"in use: {', '.join(printable(h, 80) for h in tenant)}; a window on a multi-tenant host "
                           "can carry data out: it is a mitigation, not a guarantee",
                           "prefer a host that serves only packages, or vendor the dependency"))
    lines.append(_line("catalog", "kit hosts", Status.PASS,
                       f"always reachable, and the catalog cannot change them: {', '.join(hosts_mod.KIT_HOSTS)}"))
    lines.append(_line("catalog", "probe", Status.PASS,
                       "the closed-network probe checks the hosts the window opened; it does not check the kit hosts"))
    return lines


# -- machine layer -----------------------------------------------------------------------------------------------

def machine_layer(ctx: SetupContext, *, full: bool = False) -> list[Line]:
    checks = [c for c in REGISTRY if full or c.cheap]
    return [Line("machine", c.name, r) for c, r in run_checks(ctx, checks)]


# -- result ---------------------------------------------------------------------------------------------------------

def exit_code(lines: Sequence[Line]) -> int:
    return 1 if any(l.result.status is Status.FAIL for l in lines) else 0


def next_step(lines: Sequence[Line], *, baseline_ran: bool = False) -> str:
    failing = [l for l in lines if l.result.status is Status.FAIL]
    if failing:
        first = failing[0]
        fix = first.result.hint or first.result.message
        return f"next: fix `{first.name}` ({len(failing)} failing): {fix}"
    by = {l.name: l for l in lines if l.section == "repo"}
    gaps = [n for n in ("checks", "evidence", "briefing") if n in by and by[n].result.status is Status.WARN]
    if gaps:
        return "next: run `harness init` to propose .harness.yaml and AGENTS.md (gaps: " + ", ".join(gaps) + ")"
    warned = [l.name for l in lines if l.result.status is Status.WARN]
    tail = "" if baseline_ran else "; `harness doctor --baseline` proves the install and checks in a VM"
    if warned:
        return f"ready, with warnings ({', '.join(warned)}){tail}"
    return f"ready: `harness run \"<task>\"`{tail}"


def format_lines(lines: Sequence[Line]) -> list[str]:
    """The section headings and status lines, with a ``fix:`` line under each warning or failure."""
    width = max((len(l.name) for l in lines), default=0)
    out: list[str] = []
    section = None
    for l in lines:
        if l.section != section:
            section = l.section
            out.append(f"{section}:")
        r = l.result
        out.append(f"  {r.status.value.upper():<4}  {l.name:<{width}}  {r.message}")
        if r.hint and r.status in (Status.FAIL, Status.WARN):
            pad = f"        {'':<{width}}  "
            out.append(f"{pad}fix: " + r.hint.replace("\n", "\n" + pad + "     "))
    return out


def render(lines: Sequence[Line], *, baseline_ran: bool = False) -> str:
    out = ["harness doctor", *format_lines(lines)]
    failed = sum(1 for l in lines if l.result.status is Status.FAIL)
    warned = sum(1 for l in lines if l.result.status is Status.WARN)
    out.append(f"{len(lines)} checks: {failed} failed, {warned} warnings")
    out.append(next_step(lines, baseline_ran=baseline_ran))
    return "\n".join(out) + "\n"


# -- baseline layer (design D7) ---------------------------------------------------------------------------------------

from .runstore import OUTCOME_DIAGNOSED  # noqa: E402


def _check_line(outcome) -> Line:
    from .verdict.types import FAILING_STATUSES
    evidence = "per-test" if outcome.tests is not None else "exit-only"
    took = f"{outcome.duration:.0f}s" if outcome.duration is not None else "?"
    if outcome.tests is not None:
        failing = [t for t in outcome.tests if t.status in FAILING_STATUSES]
        total = len(outcome.tests)
        if failing:
            return _line("baseline", f"check {outcome.check_id}", Status.WARN,
                         f"{len(failing)} of {total} test(s) already fail at the base commit ({took}, {evidence})",
                         "a gate compares against them, so they are not blamed on the agent; fix them to get a cleaner signal")
        return _line("baseline", f"check {outcome.check_id}", Status.PASS, f"{total} test(s) pass ({took}, {evidence})")
    if outcome.exit_code not in (0, None):
        return _line("baseline", f"check {outcome.check_id}", Status.WARN,
                     f"exits {outcome.exit_code} at the base commit ({took}, {evidence}); with no per-test report "
                     "any later failure looks the same",
                     "make the check pass at the base commit, and add a junit report (see evidence)")
    return _line("baseline", f"check {outcome.check_id}", Status.PASS, f"exits 0 ({took}, {evidence})")


def baseline_layer(facts: RepoFacts, prior: Sequence[Line], ctx: SetupContext, store_root: Path, *,
                   baseline_fn=None, adapter=None) -> tuple[list[Line], "object | None"]:
    """Run the real baseline. Returns the lines and the run folder (None when the layer was skipped)."""
    from . import runstore
    from .gate.baseline import BaselineCache, BaselineInfra, BaselineUnstable, run_baseline
    from .gate.gate import runnable_checks
    from .recipe import HostsNotApproved, RecipeError
    from .sandbox.base import SandboxError, require
    from .sandbox.sbx import SbxAdapter

    stop = [l for l in prior if l.result.status is Status.FAIL]
    if stop:
        return [_line("baseline", "baseline", Status.SKIP,
                      f"skipped: a run could not start (`{stop[0].name}` fails), so a VM would not help")], None
    policy = facts.effective_policy
    if policy is None or not policy.checks:
        return [_line("baseline", "baseline", Status.SKIP, "skipped: there are no checks to run")], None

    run = runstore.start_run(store_root, "harness doctor", facts.base_sha, facts.root)
    adapter = adapter or SbxAdapter(ctx.runner, sbx=ctx.sbx, on_event=run.log)
    fn = baseline_fn or run_baseline
    lines: list[Line] = []
    try:
        require(adapter)
        result = fn(adapter, facts.root, run, policy, runnable_checks(policy), BaselineCache(store_root),
                    tool_versions=adapter.tool_version())
    except BaselineInfra as exc:
        install = exc.reason.startswith("baseline install failed")
        lines.append(_line("baseline", "install" if install else "baseline", Status.FAIL, printable(exc.reason, 900),
                           "add the hosts named above to network.registries, or vendor the dependency" if install
                           else "fix the check so it can run at the base commit and write its report"))
        return lines, run
    except RecipeError as exc:                              # includes HostsNotApproved
        lines.append(_line("baseline", "hosts" if isinstance(exc, HostsNotApproved) else "recipe",
                           Status.FAIL, printable(exc.reason, 900),
                           "the policy owner adds the hosts to the catalog" if isinstance(exc, HostsNotApproved)
                           else "fix the recipe named above"))
        return lines, run
    except BaselineUnstable as exc:
        lines.append(_line("baseline", "stability", Status.FAIL, printable(exc.reason, 900),
                           "serialise or repair the flipping tests (for example `go test -p 1`), or raise "
                           "`stability.unstable_threshold` for this check"))
        return lines, run
    except SandboxError as exc:
        lines.append(_line("baseline", "baseline", Status.FAIL, f"the sandbox failed: {printable(exc, 300)}",
                           "run `harness setup` to see what is wrong with the machine"))
        return lines, run
    if result.from_cache:
        lines.append(_line("baseline", "install", Status.PASS, "cached baseline reused: the install was not re-run"))
    else:
        what = f"`{printable(policy.install, 80)}` succeeded" if policy.install else "no install step"
        lines.append(_line("baseline", "install", Status.PASS, what))
    for check in policy.checks:
        lines.append(_check_line(result.outcomes[check.id]))
    lines.append(_line("baseline", "cache", Status.PASS, "the baseline is cached: a following `harness run` reuses it"
                       if not result.from_cache else "a following `harness run` reuses this baseline"))
    return lines, run


def end_doctor_run(run, facts: RepoFacts, lines: Sequence[Line]) -> None:
    """Finish the doctor's run folder with outcome ``diagnosed`` and the findings in its report."""
    from .runstore import ReportCheck, ReportData
    policy = facts.effective_policy
    notes = [f"{l.result.status.value.upper()} {l.section}/{l.name}: {l.result.message}"
             + (f" (fix: {l.result.hint})" if l.result.hint and l.result.status in (Status.FAIL, Status.WARN) else "")
             for l in lines]
    run.end(ReportData(
        OUTCOME_DIAGNOSED, None, policy_source=policy.source.value if policy else None,
        policy_hash=policy.sha256 if policy else None,
        checks=[ReportCheck(c.id, c.source.value, c.run) for c in (policy.checks if policy else ())], notes=notes))


def doctor_command(out: TextIO, *, cwd: Path | None = None, full: bool = False, baseline: bool = False,
                   ctx: SetupContext | None = None, scanner: Callable[[Path], RepoFacts] = scan,
                   store_root: Path | None = None, baseline_fn=None, adapter=None) -> int:
    """Print the readiness report and return the exit code (0 nothing failed, 1 something failed)."""
    from . import runstore
    ctx = ctx or SetupContext()
    lines = machine_layer(ctx, full=full)
    facts = scanner(Path(cwd or Path.cwd()))
    lines += repo_layer(facts)
    lines += catalog_layer(facts, Path(store_root or runstore.store_root()))
    ran = False
    if baseline:
        extra, run = baseline_layer(facts, lines, ctx, Path(store_root or runstore.store_root()),
                                    baseline_fn=baseline_fn, adapter=adapter)
        lines += extra
        ran = run is not None
        if run is not None:
            end_doctor_run(run, facts, lines)
            lines.append(_line("baseline", "run folder", Status.PASS, f"{run.path}"))
    out.write(render(lines, baseline_ran=ran))
    return exit_code(lines)
