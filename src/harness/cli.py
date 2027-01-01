"""``harness`` command line. Thin wrapper over the library functions (design D14)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable, Sequence, TextIO

from . import gitutil, inference, policy as policy_mod, runstore
from .budget import BudgetError, resolve_budget
from .finalize import finalize
from .runstore import (OUTCOME_ESCALATE, OUTCOME_PASS, OUTCOME_PASS_WITH_FINDINGS, OUTCOME_STARTED, ReportCheck,
                       ReportData)
from .safefs import UnsafePathError
from .credential_cli import credential_command
from .sandbox.setup import setup_command
from .sandbox.signals import terminate_as_exception

EXIT_OK = 0
EXIT_ESCALATED = 1
EXIT_USAGE = 2

NO_CHECKS_NOTES = (
    "No checks could be found, so there is nothing to judge the agent's work.",
    "Declare checks in `.harness.yaml` and commit it, for example:",
    "  `checks:` with one entry that has an `id` and a `run` command (and optional `reports`).",
    "Or add a recognised manifest at the base commit: pyproject.toml, package.json with a "
    "`test` script, go.mod, a Makefile with a `test` target, or pom.xml.",
)


def _report_checks(pol: policy_mod.Policy) -> list[ReportCheck]:
    return [ReportCheck(c.id, c.source.value, c.run) for c in pol.checks]


def run_command(
    task: str,
    may_change: Sequence[str] = (),
    cwd: Path | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    execute: Callable | None = None,
    budget: float | None = None,
) -> int:
    """Start a run: record it, load or infer policy, run the writer loop, write the log and report.

    ``execute`` runs the writer phase (see ``harness.orchestrate.execute``). None stops after policy, offline.
    """
    out = out or sys.stdout
    err = err or sys.stderr
    cwd = Path(cwd or Path.cwd())

    if budget is not None:
        try:
            resolve_budget(budget, None)
        except BudgetError as exc:
            print(f"error: --budget: {exc}", file=err)
            return EXIT_USAGE

    try:
        base_sha = gitutil.head_sha(cwd)
    except gitutil.GitError as exc:
        print(f"error: needs a git repository with at least one commit: {exc}", file=err)
        return EXIT_USAGE

    try:
        run = runstore.start_run(runstore.store_root(), task, base_sha, cwd)
    except (UnsafePathError, OSError) as exc:
        print(f"error: cannot create run folder: {exc}", file=err)
        return EXIT_USAGE

    try:
        return _drive(run, task, tuple(may_change), cwd, out, err, execute, budget)
    except (UnsafePathError, OSError) as exc:
        print(f"error: run store failure: {exc}", file=err)
        return EXIT_USAGE


def _drive(run: runstore.Run, task: str, may_change: tuple[str, ...], cwd: Path,
           out: TextIO, err: TextIO, execute: Callable | None = None, budget: float | None = None) -> int:
    base_sha = run.base_sha
    load = policy_mod.load_policy(cwd, base_sha, may_change)
    if load.notice:
        print(f"notice: {load.notice}", file=err)
        run.log("policy.notice", message=load.notice)

    pol: policy_mod.Policy | None = None
    if load.kind == "invalid":
        run.log("policy.invalid", errors=list(load.errors))
        return _finish(run, out, ReportData(OUTCOME_ESCALATE, "bad-policy", errors=load.errors))
    if load.kind == "declared":
        pol = load.policy
    else:
        try:
            pol = inference.infer_checks(cwd, base_sha, may_change)
        except gitutil.GitError as exc:
            errors = (f"cannot read base commit: {exc}",)
            run.log("policy.invalid", errors=list(errors))
            return _finish(run, out, ReportData(OUTCOME_ESCALATE, "bad-policy", errors=errors))

    if pol is None:
        return _finish(run, out, ReportData(OUTCOME_ESCALATE, "no-checks", notes=NO_CHECKS_NOTES))

    run.log("policy.loaded", source=pol.source.value, sha256=pol.sha256,
            checks=[{"id": c.id, "source": c.source.value} for c in pol.checks])
    base = dict(policy_source=pol.source.value, policy_hash=pol.sha256, checks=_report_checks(pol))
    if not pol.checks:
        return _finish(run, out, ReportData(
            OUTCOME_ESCALATE, "no-checks", notes=("The policy declares `checks: []`.", *NO_CHECKS_NOTES),
            **base))
    notes = []
    if pol.source is policy_mod.Source.INFERRED:
        notes.append("Checks are INFERRED: exit code only, no per-test comparison.")
    if execute is None:
        notes.insert(0, "The writer loop was not run (no executor); the run stops after policy.")
        return _finish(run, out, ReportData(OUTCOME_STARTED, notes=notes, **base))
    try:
        budget_usd = resolve_budget(budget, pol)
    except BudgetError as exc:
        run.log("policy.invalid", errors=[str(exc)])
        return _finish(run, out, ReportData(OUTCOME_ESCALATE, "bad-policy", errors=(f"paths.standard.budget_usd: {exc}",),
                                            **base))
    try:
        result = execute(run, pol, task, may_change, cwd, runstore.store_root(), budget_usd=budget_usd)
    except BaseException as exc:          # Ctrl-C or a bug: the VMs are already destroyed; still write the record
        label = "interrupted" if isinstance(exc, KeyboardInterrupt) else f"{type(exc).__name__}: {exc}"
        _finish(run, out, ReportData(OUTCOME_ESCALATE, "infra", notes=[f"The run stopped: {label}"], **base))
        raise
    return _finish(run, out, finalize(run, pol, result, cwd, may_change=may_change, budget_usd=budget_usd,
                                      notes=notes, **base))


def _finish(run: runstore.Run, out: TextIO, data: ReportData) -> int:
    report = run.end(data)
    print(f"run {run.run_id}: {runstore.verdict_label(data.outcome, data.reason)}", file=out)
    print(f"report: {report}", file=out)
    ok = (OUTCOME_STARTED, OUTCOME_PASS, OUTCOME_PASS_WITH_FINDINGS)
    return EXIT_OK if data.outcome in ok else EXIT_ESCALATED


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harness")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="start a run for a task")
    run.add_argument("task", help="what the agent should do")
    run.add_argument("--may-change", action="append", default=[], metavar="GLOB",
                     help="allow this task to change a protected path or test pattern (repeatable)")
    run.add_argument("--budget", type=float, default=None, metavar="USD",
                     help="spending cap for the run in US dollars (estimated); default from the policy, else 10")
    ini = sub.add_parser("init", help="propose .harness.yaml and AGENTS.md for this repository (prints by default)")
    ini.add_argument("--write", action="store_true",
                     help="create the proposed files in the working tree (never overwrites; does not run git)")
    ini.add_argument("--discover", action="store_true",
                     help="read the repo's own lint, type, docs and test commands, prove them in a VM, and propose them")
    ini.add_argument("--no-model", action="store_true", help="with --discover: the deterministic pass only (no model, free)")
    ini.add_argument("--budget", type=float, default=None, metavar="USD",
                     help="with --discover: cap for the model pass in US dollars (estimated); default 1")
    sub.add_parser("setup", help="check this machine: sandbox backend, login, network policy")
    doc = sub.add_parser("doctor", help="say what is missing before a run: machine and repository")
    doc.add_argument("--full", action="store_true", help="also run the VM smoke test and the model canary")
    doc.add_argument("--baseline", action="store_true", help="also run the baseline in a VM (no model tokens)")
    hosts = sub.add_parser("hosts", help="the host catalog: what is waiting for the policy owner to approve")
    hosts_sub = hosts.add_subparsers(dest="hosts_action", required=True)
    hosts_sub.add_parser("pending", help="list hosts a run was denied, with counts (read-only)")
    cred = sub.add_parser("credential", help="manage the model credential (subscription token)")
    cred_sub = cred.add_subparsers(dest="credential_action", required=True)
    cred_set = cred_sub.add_parser("set", help="create a token with `claude setup-token` and store it safely")
    cred_set.add_argument("--replace", action="store_true", help="replace an existing stored credential")
    cred_set.add_argument("--from-stdin", action="store_true",
                          help="read the token from one line of standard input; run nothing, prompt for nothing")
    cred_set.add_argument("--skip-login", action="store_true",
                          help="do not run `claude setup-token`; you already have a token to paste")
    cred_sub.add_parser("status", help="show where the credential comes from, without revealing it")
    cred_rm = cred_sub.add_parser("remove", help="delete the stored credential")
    cred_rm.add_argument("--keychain", action="store_true", help="also delete the keychain item")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        if not args.task.strip():
            parser.error("task must not be empty")
        with terminate_as_exception():
            from .orchestrate import execute
            return run_command(args.task, args.may_change, execute=execute, budget=args.budget)
    if args.command == "init":
        if args.discover:
            from .discover.command import discover_command
            with terminate_as_exception():
                return discover_command(sys.stdout, write=args.write, no_model=args.no_model, budget=args.budget)
        if args.no_model or args.budget is not None:
            parser.error("--no-model and --budget need --discover")
        from .init_cmd import init_command
        return init_command(sys.stdout, write=args.write)
    if args.command == "doctor":
        from .doctor import doctor_command
        with terminate_as_exception():
            return doctor_command(sys.stdout, full=args.full, baseline=args.baseline)
    if args.command == "hosts":
        from . import hosts as hosts_mod
        sys.stdout.write(hosts_mod.render_pending(hosts_mod.read_pending(runstore.store_root())))
        return EXIT_OK
    if args.command == "setup":
        with terminate_as_exception():
            return setup_command(sys.stdout)
    if args.command == "credential":
        with terminate_as_exception():
            return credential_command(
                args.credential_action, replace=getattr(args, "replace", False),
                from_stdin=getattr(args, "from_stdin", False), skip_login=getattr(args, "skip_login", False),
                keychain=getattr(args, "keychain", False))
    parser.error(f"unknown command {args.command}")
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
