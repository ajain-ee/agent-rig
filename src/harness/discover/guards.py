"""What a proposal may contain (spec check-discovery, design D6).

Applied to every proposal, from the deterministic pass or from the model, after the real policy parser has accepted
it. A proposal never widens trust: only ``checks``, ``install``, ``network.registries`` and ``root`` are allowed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..repo_scan import printable
from .classify import _tokens, split_commands

ALLOWED_KEYS = ("checks", "install", "network", "root")
ALLOWED_CHECK_KEYS = ("id", "run", "reports")
MAX_CHECKS = 8
DEFAULT_INSTALL = "uv sync --frozen"
DEFAULT_REGISTRIES = ("pypi.org", "files.pythonhosted.org")
EXCLUDE_FLAGS = ("-k", "--deselect", "--ignore", "--ignore-glob", "--lf", "-x")
_TRIVIAL_SINGLE = re.compile(r"^(true|:|exit\s+0|echo\b[^|]*)$")
_TRIVIAL_TAIL = re.compile(r"(\|\||;)\s*(true|:|exit\s+0)\s*$")


@dataclass
class Guarded:
    errors: list[str] = field(default_factory=list)          # the proposal is invalid; the model is told these
    notes: list[str] = field(default_factory=list)           # things the guard changed or dropped
    warnings: dict[str, list[str]] = field(default_factory=dict)   # check id -> warning comments
    registries: tuple[str, ...] = ()
    install: str | None = None


def is_trivial(command: str) -> bool:
    """A command that cannot fail: ``true``, ``:``, ``exit 0``, only ``echo``, or ending in ``|| true`` / ``; true``."""
    text = command.strip()
    if _TRIVIAL_TAIL.search(text):
        return True
    parts = split_commands(text)
    return bool(parts) and all(_TRIVIAL_SINGLE.match(p) for p in parts)


def exclusion_flags(command: str) -> list[str]:
    """The flags in a pytest command that skip tests."""
    found: list[str] = []
    for part in split_commands(command):
        try:
            values = [v for _, _, v in _tokens(part)]
        except ValueError:
            continue
        if not any(v.rsplit("/", 1)[-1] == "pytest" for v in values):
            continue
        for v in values:
            for flag in EXCLUDE_FLAGS:
                hit = v == flag or v.startswith(flag + "=") or (flag == "-k" and v.startswith("-k") and len(v) > 2
                                                                 and not v.startswith("--"))
                if hit and flag not in found:
                    found.append(flag)
    return found


def guard(data: Any, texts: Mapping[str, str]) -> Guarded:
    """Check parsed policy ``data`` (already accepted by ``validate_policy``). ``texts`` are the source files read."""
    g = Guarded()
    if not isinstance(data, dict):
        g.errors.append("the proposal must be a mapping")
        return g
    for key in data:
        if key not in ALLOWED_KEYS:
            g.errors.append(f"the key `{printable(key, 40)}` is not allowed in a proposal "
                            f"(allowed: {', '.join(ALLOWED_KEYS)})")
    if data.get("root", ".") not in (".", ""):
        g.errors.append("`root` must be `.`: monorepos are not supported by discovery yet")
    checks = data.get("checks") or []
    if len(checks) > MAX_CHECKS:
        g.errors.append(f"at most {MAX_CHECKS} checks are allowed, the proposal has {len(checks)}")
    for raw in checks:
        if not isinstance(raw, dict):
            continue
        cid = printable(raw.get("id", "?"), 40)
        for key in raw:
            if key not in ALLOWED_CHECK_KEYS:
                g.errors.append(f"check `{cid}`: the key `{printable(key, 40)}` is not allowed "
                                f"(allowed: {', '.join(ALLOWED_CHECK_KEYS)})")
        run = raw.get("run")
        if not isinstance(run, str):
            continue
        if is_trivial(run):
            g.errors.append(f"check `{cid}` is rejected: `{printable(run, 80)}` always passes, so it proves nothing")
        flags = exclusion_flags(run)
        if flags:
            g.warnings[cid] = [f"WARNING: this command skips tests ({', '.join(flags)}); confirm this is intended"]
    net = data.get("network")
    wanted = tuple(net.get("registries") or ()) if isinstance(net, dict) else ()
    blob = "\n".join(texts.values())
    keep = []
    for host in wanted:
        if host in DEFAULT_REGISTRIES or host in blob:
            keep.append(host)
        else:
            g.notes.append(f"registry host `{printable(host, 80)}` dropped: it is not a default host and no source "
                           "file names it")
    g.registries = tuple(keep)
    install = data.get("install")
    if isinstance(install, str):
        if install.strip() == DEFAULT_INSTALL or install.strip() in blob:
            g.install = install
        else:
            g.errors.append(f"the install command `{printable(install, 80)}` is not allowed: only `{DEFAULT_INSTALL}` "
                            "or a command a source file already contains")
    return g
