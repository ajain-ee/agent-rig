"""``harness init``: propose the files a repo needs for the harness (design D9 to D11; spec harness-init).

Reads the base commit through :mod:`repo_scan`, proposes only what it can prove, validates the proposal with the real
policy parser, and prints it. ``--write`` creates the files in the working tree and never overwrites one. It never runs
a git command that changes the repository: the harness reads policy and ``AGENTS.md`` from the commit, so it says what
to commit and stops there.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TextIO

from . import hosts as hosts_mod, policy as policy_mod, runstore, safefs
from .doctor import format_lines, repo_layer
from .repo_scan import RepoFacts, printable, scan
from .report import code

POLICY_FILE = ".harness.yaml"
AGENTS_FILE = "AGENTS.md"
CHECK_ID = "unit"
CHECK_RUN = "uv run --no-sync pytest -q --junitxml=$HARNESS_OUT/unit.xml"
INSTALL = "uv sync --frozen"
REGISTRIES = ("pypi.org", "files.pythonhosted.org")
FILE_MODE = 0o644


class InitError(Exception):
    """A proposal failed its own validation: a bug, so nothing is shown or written."""


@dataclass
class Proposal:
    policy_text: str | None = None
    agents_text: str | None = None
    refusals: list[str] = field(default_factory=list)      # why there is no policy proposal
    kept: list[str] = field(default_factory=list)          # files left alone, with the reason
    notes: list[str] = field(default_factory=list)


# -- the proposal -------------------------------------------------------------------------------------------------

def _exists(root: Path, name: str) -> bool:
    return os.path.lexists(root / name)                    # a dangling symlink counts: it is in the way


def policy_text(facts: RepoFacts) -> str:
    lines = [
        f"# Proposed by `harness init` from the commit {facts.base_sha[:12]}: pyproject.toml, uv.lock (pytest is in it).",
        "# Review it, then commit it: a run reads this file from the commit, never from the working tree.",
        "checks:",
        f"  # `{CHECK_ID}`: pytest from the uv.lock environment. --no-sync because the network is closed after the install.",
        "  # The junit report goes to $HARNESS_OUT (outside the repo), which gives per-test evidence.",
        f"  - id: {CHECK_ID}",
        f"    run: {CHECK_RUN}",
        f"    reports: {{junit: {CHECK_ID}.xml}}",
        "# Runs once, with the network open only for the hosts below; the VM has no network afterwards.",
        f"install: {INSTALL}",
        "network:",
        f"  registries: [{', '.join(REGISTRIES)}]",
    ]
    if facts.sources:
        lines.append("# NOTE: git or path dependencies were found. They are NOT added as hosts (a guess is worse than a")
        lines.append("# comment). If the install fails on one, add the host it needs above or vendor it under vendor/:")
        lines += [f"#   {s}" for s in facts.sources]
    return "\n".join(lines) + "\n"


def validate(text: str) -> None:
    """The real parser and validator, plus the keys this proposal promises. Raises :class:`InitError`."""
    raw = text.encode("utf-8")
    try:
        data = policy_mod.parse_yaml(raw)
    except policy_mod.PolicyYAMLError as exc:
        raise InitError(f"the proposed {POLICY_FILE} is not valid YAML: {exc}") from exc
    policy, errors = policy_mod.validate_policy(data, policy_mod.policy_hash(raw), ())
    if errors or policy is None:
        raise InitError(f"the proposed {POLICY_FILE} does not validate: {'; '.join(errors)}")
    (check,) = policy.checks
    if (check.id, check.spec.junit, policy.install, policy.network_registries) != (CHECK_ID, f"{CHECK_ID}.xml", INSTALL, REGISTRIES):
        raise InitError("the proposed policy does not have the keys init promises")


def _refusals(facts: RepoFacts) -> list[str]:
    py = "pyproject.toml" in facts.manifests
    if not py:
        others = [m for m in facts.manifests if m != "pyproject.toml"]
        if others:
            return [f"the repository uses {', '.join(others)}, and the sandbox image cannot run that stack yet "
                    "(it has python3, uv, pip, git, make, curl, docker, jq; no node, go, java, cargo, ruby)"]
        return ["no pyproject.toml, package.json, go.mod, Makefile or pom.xml was found at the commit, so there is "
                "nothing to propose from"]
    if not facts.has_uv_lock:
        return ["pyproject.toml has no uv.lock at the commit: run `uv lock` and commit uv.lock, then run `harness init` again"]
    if not facts.pytest_in_lock:
        return ["pytest is not in uv.lock, so `uv sync --frozen` would not install it: add pytest to a dependency "
                "group (for example `dev`), run `uv lock`, commit both files, then run `harness init` again"]
    return []


def agents_text(facts: RepoFacts, commands: list[str]) -> str:
    lines = [
        f"<!-- Proposed by `harness init` from the commit {facts.base_sha[:12]}. It lists facts only (commands and "
        "paths); fill in the TODO lines. The harness quotes this file into the agent's briefing. -->",
        "",
        "# Project",
        "",
        "TODO: one or two sentences on what this project is and who uses it.",
        "",
        "## Checks the harness runs",
        "",
    ]
    lines += [f"- {code(c, 400)}" for c in commands] or ["- TODO: no checks were found at the commit."]
    lines += ["", "## Layout", ""]
    if facts.top_dirs:
        lines += [f"- {code(d + '/', 80)} ({n} file{'s' if n != 1 else ''})" for d, n in facts.top_dirs]
        hidden = facts.extra_counts.get("dirs", len(facts.top_dirs)) - len(facts.top_dirs)
        if hidden > 0:
            lines.append(f"- ... and {hidden} more top-level directories")
    else:
        lines.append("- No top-level directories at the commit.")
    lines += ["", "## Conventions", "", "TODO: code style, naming, how to run the tests locally, what not to touch.", ""]
    return "\n".join(lines)


def propose(facts: RepoFacts, root: Path) -> Proposal:
    """What ``init`` would write, and what it leaves alone and why. Raises :class:`InitError` on a bad proposal."""
    p = Proposal()
    if not facts.has_commit:
        p.refusals.append(f"no usable repository: {facts.error}. Run `git init` and make a commit first.")
        return p
    policy_in_the_way = facts.policy.kind in ("declared", "invalid") or _exists(root, POLICY_FILE)
    if policy_in_the_way:
        where = "committed" if facts.policy.kind in ("declared", "invalid") else "present in the working tree (not committed)"
        p.kept.append(f"{POLICY_FILE} is {where}; init never overwrites a file. Run `harness doctor` to see what it needs.")
        p.refusals.append(f"{POLICY_FILE} already exists")
        commands = [c.run for c in facts.effective_policy.checks] if facts.effective_policy else []
    else:
        p.refusals += _refusals(facts)
        commands = []
        if not p.refusals:
            text = policy_text(facts)
            validate(text)
            p.policy_text = text
            commands = [CHECK_RUN]
    if facts.has_agents_md or _exists(root, AGENTS_FILE):
        p.kept.append(f"{AGENTS_FILE} already exists; kept as it is.")
    elif p.policy_text is not None or policy_in_the_way:
        p.agents_text = agents_text(facts, commands)
    if facts.uncommitted:
        names = ", ".join(path for _, path in facts.uncommitted)
        p.notes.append(f"init read the committed versions; these differ in your working tree: {names}")
    return p


# -- output ---------------------------------------------------------------------------------------------------------

def _block(title: str, text: str) -> list[str]:
    bar = "-" * 60
    return [f"{bar}", f"{title}", f"{bar}", text.rstrip("\n"), bar]


def commit_commands(files: list[str]) -> list[str]:
    return [f"git add {' '.join(files)}", 'git commit -m "Add harness policy and AGENTS.md"']


def catalog_lines(hosts, store_root: Path) -> list[str]:
    """What the host catalog needs for the proposed policy. Printed only: the catalog is organisation-owned."""
    load = hosts_mod.load_catalog(store_root)
    missing = hosts_mod.unapproved(hosts, load)
    if not missing:
        return [f"host catalog: {load.path} already approves {', '.join(hosts)}"]
    return [f"host catalog: a run needs these hosts approved in {load.path}, which the policy owner maintains "
            "(init never writes it):", hosts_mod.snippet(missing, load.path)]


def write_files(root: Path, files: dict[str, str]) -> tuple[list[str], list[str]]:
    """Create each file exclusively through ``safefs``. Returns (written, problems); never overwrites."""
    written, problems = [], []
    for name, text in files.items():
        try:
            safefs.write_new(root, name, text, mode=FILE_MODE)
            written.append(name)
        except FileExistsError:
            problems.append(f"{name} already exists (or is a symlink); not touched")
        except (safefs.UnsafePathError, OSError) as exc:
            problems.append(f"{name} was not written: {printable(exc, 160)}")
    return written, problems


def init_command(out: TextIO, *, cwd: Path | None = None, write: bool = False,
                 scanner: Callable[[Path], RepoFacts] = scan) -> int:
    """Print the proposal; with ``write`` create the files. Exit 0 when a policy was proposed, 1 when none could be,
    2 on an internal error."""
    start = Path(cwd or Path.cwd())
    facts = scanner(start)
    root = facts.root or start
    out.write("harness init\n")
    if facts.has_commit:
        out.write(f"read the commit {facts.base_sha[:12]} (the working tree is not read)\n\n")
        out.write("\n".join(format_lines(repo_layer(facts))) + "\n\n")
    try:
        p = propose(facts, root)
    except InitError as exc:
        out.write(f"internal error: {exc}\nnothing was proposed or written.\n")
        return 2
    files = {k: v for k, v in ((POLICY_FILE, p.policy_text), (AGENTS_FILE, p.agents_text)) if v is not None}
    for note in p.kept:
        out.write(f"kept: {note}\n")
    for note in p.notes:
        out.write(f"note: {note}\n")
    if p.policy_text is None:
        for reason in p.refusals:
            out.write(f"no {POLICY_FILE} proposed: {reason}\n")
    for name, text in files.items():
        out.write("\n".join(_block(f"proposed {name}", text)) + "\n")
    if write and files:
        written, problems = write_files(root, files)
        for name in written:
            out.write(f"wrote {name}\n")
        for problem in problems:
            out.write(f"not written: {problem}\n")
        files = {k: v for k, v in files.items() if k in written}
    if p.policy_text is not None:
        out.write("\n".join(catalog_lines(REGISTRIES, runstore.store_root())) + "\n")
    if files:
        out.write("\nnext:\n")
        step = 1
        if not write:
            out.write(f"  {step}. run `harness init --write` to create the file(s), or copy the text above\n")
            step += 1
        out.write(f"  {step}. review them; the harness reads policy and {AGENTS_FILE} from the commit, so commit them:\n")
        for c in commit_commands(list(files)):
            out.write(f"       {c}\n")
        out.write(f"  {step + 1}. `harness doctor --baseline` proves the install and checks in a VM\n")
    return 0 if p.policy_text is not None else 1
