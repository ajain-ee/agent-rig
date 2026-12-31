"""``harness setup``: a one-time check of this machine (design D9).

Checks are small independent functions held in a registry, so later stories
(S4: credential, model canary) add checks without touching these.
"""

from __future__ import annotations

import json
import re
import json
import secrets
import shutil
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Sequence, TextIO

from .base import ExecResult, Runner, SandboxError, sandbox_session
from .sbx import TESTED_VERSION, SbxAdapter, SubprocessRunner
from ..injector import InjectorUnreachable, model_injector
from ..injector.credential import CredentialError, Token, load_token
from ..models import PINNED_MODELS, TESTED_CLAUDE_VERSION
from ..verdict.types import RunState

INSTALL_HINT = "install it: brew trust docker/tap && brew install docker/tap/sbx"
_VERSION_RE = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
SMOKE_TIMEOUT = 60.0
CANARY_TIMEOUT = 120.0
CANARY_PROMPT = "reply with OK"
_CLAUDE_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class Status(str, Enum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


@dataclass(frozen=True)
class CheckResult:
    status: Status
    message: str
    hint: str = ""


@dataclass
class SetupContext:
    """What checks may use. Everything outside this machine is injectable."""

    runner: Runner = field(default_factory=SubprocessRunner)
    sbx: str = "sbx"
    which: Callable[[str], str | None] = shutil.which
    token_loader: Callable[[], tuple[Token, str]] = load_token
    injector_factory: Callable[[Token], AbstractContextManager[Any]] = model_injector
    _diagnose: dict | None = field(default=None, repr=False)

    def adapter(self) -> SbxAdapter:
        return SbxAdapter(self.runner, sbx=self.sbx)

    def call(self, *args: str, timeout: float = 60.0):
        return self.runner.run([self.sbx, "--no-input", *args], timeout=timeout)

    def diagnose(self) -> dict:
        """``sbx diagnose --json`` once. Exit status is ignored: failing checks set it."""
        if self._diagnose is None:
            res = self.call("diagnose", "--json")
            try:
                data = json.loads(res.stdout)
                checks = {c["id"]: c for c in data["checks"]}
            except (ValueError, KeyError, TypeError):
                detail = res.stderr.decode("utf-8", "replace").strip() or "no JSON output"
                raise SandboxError(f"cannot read `sbx diagnose --json`: {detail}") from None
            self._diagnose = checks
        return self._diagnose


CheckFn = Callable[[SetupContext], CheckResult]


@dataclass(frozen=True)
class SetupCheck:
    name: str
    fn: CheckFn
    requires: tuple[str, ...] = ()
    cheap: bool = True            # False: creates a VM or calls the model (``harness doctor`` skips it unless --full)


REGISTRY: list[SetupCheck] = []


def register(name: str, requires: Sequence[str] = (), *, cheap: bool = True) -> Callable[[CheckFn], CheckFn]:
    def deco(fn: CheckFn) -> CheckFn:
        REGISTRY.append(SetupCheck(name, fn, tuple(requires), cheap))
        return fn
    return deco


# -- checks --------------------------------------------------------------------------

def _version(text: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.search(text)
    return tuple(int(g) for g in m.groups()) if m else None  # type: ignore[return-value]


def _fmt(v: tuple[int, ...]) -> str:
    return "v" + ".".join(str(p) for p in v)


@register("sbx")
def check_sbx(ctx: SetupContext) -> CheckResult:
    if ctx.which(ctx.sbx) is None:
        return CheckResult(Status.FAIL, "`sbx` is not on PATH", INSTALL_HINT)
    try:
        res = ctx.call("version", timeout=30)
    except SandboxError as exc:
        return CheckResult(Status.FAIL, str(exc), INSTALL_HINT)
    version = _version(res.stdout.decode("utf-8", "replace"))
    if res.returncode != 0 or version is None:
        return CheckResult(Status.WARN, "found `sbx` but could not read its version",
                           f"tested with {_fmt(TESTED_VERSION)}")
    if version != TESTED_VERSION:
        return CheckResult(Status.WARN, f"sbx {_fmt(version)} is untested (tested with {_fmt(TESTED_VERSION)})",
                           "behaviour may differ; run the sbx integration tests")
    return CheckResult(Status.PASS, f"sbx {_fmt(version)}")


def _diag_check(check_id: str, label: str, fallback_hint: str) -> CheckFn:
    def check(ctx: SetupContext) -> CheckResult:
        try:
            item = ctx.diagnose().get(check_id)
        except SandboxError as exc:
            return CheckResult(Status.FAIL, str(exc), "run `sbx diagnose`")
        if item is None:
            return CheckResult(Status.FAIL, f"`sbx diagnose` did not report {check_id!r}",
                               "this sbx version may be newer than the harness supports")
        status, message = item.get("status"), str(item.get("message", ""))
        if status == "pass":
            return CheckResult(Status.PASS, f"{label}: {message}")
        hint = str(item.get("hint") or "") or fallback_hint
        return CheckResult(Status.WARN if status == "warn" else Status.FAIL, f"{label}: {message}", hint)
    return check


register("daemon", ["sbx"])(_diag_check("daemon", "daemon", "run `sbx diagnose`"))
register("virtualization", ["sbx"])(_diag_check("virtualization", "virtualization", "run `sbx diagnose`"))
register("login", ["sbx"])(_diag_check("authentication", "login", "run `sbx login`"))


@register("deny-all", ["sbx", "daemon"])
def check_deny_all(ctx: SetupContext) -> CheckResult:
    hint = "run `sbx policy init deny-all`"
    try:
        item = ctx.diagnose().get("global-network-policy")
    except SandboxError as exc:
        return CheckResult(Status.FAIL, str(exc), "run `sbx diagnose`")
    if item is None or item.get("status") != "pass":
        return CheckResult(Status.FAIL, "global network policy is not initialised", hint)
    res = ctx.call("policy", "ls", "--json", "--decision", "deny")
    try:
        rules = json.loads(res.stdout)["rules"]
    except (ValueError, KeyError, TypeError):
        return CheckResult(Status.FAIL, "cannot read `sbx policy ls --json`", "run `sbx policy ls`")
    for rule in rules:
        if (rule.get("id") == "default-deny-all" and rule.get("scope") == "global"
                and rule.get("resource_type") == "network" and rule.get("decision") == "deny"
                and rule.get("status") == "active"):
            return CheckResult(Status.PASS, "global network policy is deny-all")
    return CheckResult(Status.FAIL, "global network policy is not deny-all", hint)


@register("smoke-test", ["sbx", "daemon", "virtualization", "login", "deny-all"], cheap=False)
def check_smoke(ctx: SetupContext) -> CheckResult:
    adapter = ctx.adapter()
    name = f"harness-setup-{secrets.token_hex(4)}"
    try:
        with sandbox_session(adapter, name) as handle:
            results: list[ExecResult] = [adapter.exec(handle, ["true"], timeout=SMOKE_TIMEOUT)
                                         for _ in range(2)]
    except SandboxError as exc:
        return CheckResult(Status.FAIL, f"could not create, run in, and remove a test VM: {exc}",
                           "run `sbx diagnose`; remove leftovers with `sbx rm --force harness-setup-*`")
    for r in results:
        if r.run_state is not RunState.EXITED or r.exit_code != 0:
            return CheckResult(Status.FAIL, f"test VM misbehaved: {r.run_state.value} "
                               f"(exit {r.exit_code}) {r.reason}".strip(), "run `sbx diagnose`")
    return CheckResult(Status.PASS, "created a VM, ran commands in it, kept a stable boot id, removed it")


@register("leftover-vms", ["sbx", "daemon"])
def check_leftovers(ctx: SetupContext) -> CheckResult:
    try:
        names = ctx.adapter().list_names("harness-")
    except SandboxError as exc:
        return CheckResult(Status.FAIL, str(exc), "run `sbx ls`")
    if names:
        return CheckResult(Status.WARN, f"leftover VMs: {', '.join(names)}",
                           "run `sbx rm --force " + " ".join(names) + "`")
    return CheckResult(Status.PASS, "no leftover harness VMs")


@register("gitleaks")
def check_gitleaks(ctx: SetupContext) -> CheckResult:
    if ctx.which("gitleaks") is None:
        return CheckResult(Status.WARN, "`gitleaks` is not on PATH; patches will not be scanned for secrets",
                           "install it, for example `brew install gitleaks`")
    return CheckResult(Status.PASS, "gitleaks found")


@register("credential")
def check_credential(ctx: SetupContext) -> CheckResult:
    try:
        _token, source = ctx.token_loader()
    except CredentialError as exc:
        return CheckResult(Status.FAIL, str(exc), exc.hint)
    where = "the keychain" if source == "keychain" else "a protected file"
    return CheckResult(Status.PASS, f"subscription token found in {where}")


class _CanaryFailure(Exception):
    def __init__(self, kind: str, detail: str = "", hint: str = ""):
        super().__init__(kind)
        self.kind, self.detail, self.hint = kind, detail, hint


_REJECTED = ("401", "403", "authentication", "permission", "unauthorized", "invalid x-api-key",
             "failed to authenticate", "oauth", "invalid bearer", "forbidden")
_NOT_FOUND = ("not_found", "404", "not found", "issue with the selected model", "may not exist")


def _claude_version(adapter, handle) -> tuple[int, int, int] | None:
    res = adapter.exec(handle, ["claude", "--version"], timeout=30.0)
    m = _CLAUDE_VERSION_RE.search(res.stdout_text)
    return tuple(int(g) for g in m.groups()) if m else None  # type: ignore[return-value]


def _canary_call(adapter, handle, inj, model: str) -> None:
    """One tiny call through the injector. Raises :class:`_CanaryFailure` with a classification."""
    env = inj.writer_env()
    before = inj.activity()
    res = adapter.exec(
        handle,
        ["claude", "-p", CANARY_PROMPT, "--model", model, "--max-turns", "1",
         "--output-format", "json", "--setting-sources", ""],
        timeout=CANARY_TIMEOUT, env=env, workdir="/tmp")
    seen = inj.activity().requests > before.requests
    if res.run_state is RunState.SANDBOX_DIED:
        raise _CanaryFailure("sandbox died", res.reason)
    if res.run_state is RunState.TIMED_OUT:
        if not seen:
            raise _CanaryFailure("injector unreachable", "no request reached the injector",
                                 "check `sbx policy ls` for a localhost rule on the injector port; rerun setup")
        raise _CanaryFailure("timeout", f"no answer within {int(CANARY_TIMEOUT)}s",
                             "check Anthropic status and your network, then rerun setup")
    text = res.stdout_text.strip()
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if res.exit_code == 0 and isinstance(doc, dict) and doc.get("is_error") is False:
        return
    detail = str(doc.get("result", "") if isinstance(doc, dict) else text or res.stderr_text).strip()
    detail = detail.replace(env["CLAUDE_CODE_OAUTH_TOKEN"], "<run secret>")[:200]
    lowered = detail.lower() + " " + res.stderr_text.lower()
    if not seen:
        raise _CanaryFailure("injector unreachable", detail,
                             "check `sbx policy ls` for a localhost rule on the injector port; rerun setup")
    if any(w in lowered for w in _NOT_FOUND):
        raise _CanaryFailure("model not found", detail,
                             f"{model} is pinned by this harness release; check it exists for your plan")
    if any(w in lowered for w in _REJECTED):
        raise _CanaryFailure("rejected by Anthropic", detail,
                             "run `claude setup-token` again and store the new token")
    raise _CanaryFailure("error", detail or f"exit {res.exit_code}", "rerun setup; if it repeats, report it")


@register("model-canary", ["sbx", "daemon", "virtualization", "login", "deny-all", "credential"], cheap=False)
def check_model_canary(ctx: SetupContext) -> CheckResult:
    adapter = ctx.adapter()
    try:
        token, _source = ctx.token_loader()
    except CredentialError as exc:
        return CheckResult(Status.FAIL, str(exc), exc.hint)
    name = f"harness-setup-{secrets.token_hex(4)}"
    failures: list[tuple[str, _CanaryFailure]] = []
    version = None
    try:
        with ctx.injector_factory(token) as inj:       # the VM is destroyed before the injector stops
            with sandbox_session(adapter, name, network_allow=[inj.network_rule], agent="claude") as handle:
                inj.probe(adapter, handle)
                version = _claude_version(adapter, handle)
                for model in PINNED_MODELS:
                    try:
                        _canary_call(adapter, handle, inj, model)
                    except _CanaryFailure as failure:
                        failures.append((model, failure))
                        if failure.kind in ("injector unreachable", "sandbox died"):
                            break
    except InjectorUnreachable as exc:
        return CheckResult(Status.FAIL, f"injector unreachable: {exc}",
                           "check `sbx policy ls` for a localhost rule on the injector port; rerun setup")
    except SandboxError as exc:
        return CheckResult(Status.FAIL, f"could not run the canary VM: {exc}",
                           "run `sbx diagnose`; remove leftovers with `sbx rm --force harness-setup-*`")
    if failures:
        model, failure = failures[0]
        message = "; ".join(f"{m}: {f.kind}" + (f" ({f.detail})" if f.detail else "") for m, f in failures)
        return CheckResult(Status.FAIL, f"model call failed: {message}", failure.hint)
    models = ", ".join(PINNED_MODELS)
    if version is None:
        return CheckResult(Status.WARN, f"{models} answered, but the VM's claude version could not be read",
                           f"tested with claude {'.'.join(map(str, TESTED_CLAUDE_VERSION))}")
    shown = ".".join(map(str, version))
    if version != TESTED_CLAUDE_VERSION:
        return CheckResult(Status.WARN, f"{models} answered (claude {shown} is untested)",
                           f"tested with claude {'.'.join(map(str, TESTED_CLAUDE_VERSION))}")
    return CheckResult(Status.PASS, f"{models} answered through the injector (claude {shown})")


# -- running -------------------------------------------------------------------------

def run_checks(ctx: SetupContext, checks: Sequence[SetupCheck] | None = None
               ) -> list[tuple[SetupCheck, CheckResult]]:
    """Run checks in order; a check whose requirement failed or was skipped is skipped."""
    outcomes: dict[str, Status] = {}
    results: list[tuple[SetupCheck, CheckResult]] = []
    for check in (REGISTRY if checks is None else checks):
        blocked = [r for r in check.requires if outcomes.get(r) in (Status.FAIL, Status.SKIP)]
        if blocked:
            result = CheckResult(Status.SKIP, f"skipped: {', '.join(blocked)} did not pass")
        else:
            try:
                result = check.fn(ctx)
            except SandboxError as exc:
                result = CheckResult(Status.FAIL, str(exc))
        outcomes[check.name] = result.status
        results.append((check, result))
    return results


def render(results: Sequence[tuple[SetupCheck, CheckResult]]) -> str:
    width = max((len(c.name) for c, _ in results), default=0)
    lines = ["harness setup"]
    for check, r in results:
        lines.append(f"  {r.status.value.upper():<4}  {check.name:<{width}}  {r.message}")
        if r.hint and r.status in (Status.FAIL, Status.WARN):
            lines.append(f"        {'':<{width}}  fix: {r.hint}")
    failed = sum(1 for _, r in results if r.status is Status.FAIL)
    warned = sum(1 for _, r in results if r.status is Status.WARN)
    lines.append(f"{len(results)} checks: {failed} failed, {warned} warnings")
    return "\n".join(lines) + "\n"


def exit_code(results: Sequence[tuple[SetupCheck, CheckResult]]) -> int:
    return 1 if any(r.status is Status.FAIL for _, r in results) else 0


def setup_command(out: TextIO, ctx: SetupContext | None = None) -> int:
    results = run_checks(ctx or SetupContext())
    out.write(render(results))
    return exit_code(results)
