"""Turn declared commands into candidate checks (spec check-discovery, design D4).

A fixed table maps a tool to a check id and the ``uv.lock`` package that provides it. A candidate is proposed only
when that package is locked, because the VM installs only what the lock names. Everything else is listed as
"not proposed" with the reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..repo_scan import printable
from .sources import Command, Sources, Unread

JUNIT_FLAG = "--junitxml=$HARNESS_OUT/unit.xml"
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRAPPERS = frozenset({"env", "time", "exec", "command", "nohup"})
_UV_VALUE_FLAGS = frozenset({"--python", "-p", "--group", "--extra", "--project", "--directory", "--env-file",
                             "--package", "--index"})
_JUNIT_RE = re.compile(r"--junitxml(?:=|\s+)\S+")


@dataclass(frozen=True)
class Tool:
    binary: str
    package: str
    check_id: str
    evidence: str                    # "per-test" or "exit code only"
    gives_way_to: str | None = None  # another binary that wins when both are declared


TOOLS: dict[str, Tool] = {t.binary: t for t in (
    Tool("pytest", "pytest", "unit", "per-test"),
    Tool("ruff", "ruff", "lint", "exit code only"),
    Tool("black", "black", "format", "exit code only"),
    Tool("mypy", "mypy", "types", "exit code only"),
    Tool("cog", "cogapp", "docs", "exit code only"),
    Tool("flake8", "flake8", "lint", "exit code only", gives_way_to="ruff"),
    Tool("pyright", "pyright", "types", "exit code only", gives_way_to="mypy"),
)}
FORMAT_ID = "format"                 # `ruff format ...` is a formatter check, not a lint check


@dataclass(frozen=True)
class Candidate:
    id: str
    run: str
    tool: str
    package: str
    source: str
    where: str
    evidence: str
    junit: str | None = None
    original: str = ""


@dataclass(frozen=True)
class NotProposed:
    source: str
    where: str
    text: str
    reason: str


@dataclass
class Classification:
    candidates: list[Candidate] = field(default_factory=list)
    not_proposed: list[NotProposed] = field(default_factory=list)


def _tokens(text: str) -> list[tuple[int, int, str]]:
    """``(start, end, value)`` of each shell word, quotes removed from the value. Raises ``ValueError`` if unclosed."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        start, value, quote = i, [], None
        while i < n and (quote or not text[i].isspace()):
            c = text[i]
            if quote:
                if c == quote:
                    quote = None
                elif c == "\\" and quote == '"' and i + 1 < n:
                    i += 1
                    value.append(text[i])
                else:
                    value.append(c)
            elif c in "'\"":
                quote = c
            elif c == "\\" and i + 1 < n:
                i += 1
                value.append(text[i])
            else:
                value.append(c)
            i += 1
        if quote:
            raise ValueError("unclosed quote")
        out.append((start, i, "".join(value)))
    return out


def split_commands(text: str) -> list[str]:
    """Split on ``&&`` and ``;`` outside quotes. A ``||`` or ``|`` stays inside its part (and blocks it later)."""
    parts, buf, quote, i = [], [], None, 0
    while i < len(text):
        c = text[i]
        if quote:
            buf.append(c)
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
            buf.append(c)
        elif text.startswith("&&", i):
            parts.append("".join(buf))
            buf, i = [], i + 1
        elif c == ";":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _has_shell_operator(text: str) -> bool:
    quote = None
    for i, c in enumerate(text):
        if quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c in "|<>`" or text.startswith("$(", i):
            return True
    return False


# Shell plumbing and release steps are never checks; listing them only buries the useful notes.
QUIET = frozenset({"if", "then", "else", "elif", "fi", "for", "do", "done", "while", "exit", "git", "pip", "rm", "mkdir",
                   "mv", "cp", "cd", "export", "[", "[[", "echo", "printf", "set"})


def _is_quiet(part: str) -> bool:
    words = part.split(None, 1)
    return bool(words) and (words[0] in QUIET or (len(words) == 1 and bool(_ASSIGN_RE.match(words[0]))))


class _Skip(Exception):
    pass


def _locate_tool(text: str) -> tuple[int, str, str | None]:
    """``(start of the tool word, tool binary, subcommand)`` after wrappers, env assignments and ``uv run``."""
    toks = _tokens(text)
    i = 0
    while i < len(toks):
        v = toks[i][2]
        if _ASSIGN_RE.match(v) or v in _WRAPPERS:
            i += 1
        elif v == "uv" and i + 1 < len(toks) and toks[i + 1][2] == "run":
            i += 2
            while i < len(toks) and toks[i][2].startswith("-"):
                flag = toks[i][2]
                if flag == "--with" or flag.startswith("--with="):
                    raise _Skip("it adds packages at run time with `--with`")
                i += 2 if flag in _UV_VALUE_FLAGS else 1
        else:
            break
    if i >= len(toks):
        raise _Skip("no command found")
    value = toks[i][2]
    if value in ("python", "python3") and i + 2 < len(toks) and toks[i + 1][2] == "-m":
        i += 2
        value = toks[i][2]
    tool = value.rsplit("/", 1)[-1]
    sub = toks[i + 1][2] if i + 1 < len(toks) and not toks[i + 1][2].startswith("-") else None
    return toks[i][0], tool, sub


def _rewrite(text: str, start: int, tool: str, evidence_junit: bool) -> str:
    rest = text[start:]
    word = rest.split(None, 1)[0]
    rest = tool + rest[len(word):]                       # `.venv/bin/mypy` becomes `mypy`
    if evidence_junit:
        rest = _JUNIT_RE.sub("", rest)
        rest = re.sub(r"\s+", " ", rest).strip()
        head, _, tail = rest.partition(" ")
        rest = f"{head} {JUNIT_FLAG} {tail}".strip()
    return f"uv run --no-sync {rest}"


def classify(src: Sources) -> Classification:
    """Candidates and the not-proposed list, in source order. Precedence: ruff over flake8, mypy over pyright."""
    result = Classification()
    for u in src.unread:
        result.not_proposed.append(NotProposed(u.source, u.where, u.text, u.reason))
    declared = {t for t in _declared_tools(src)}
    seen: dict[str, Candidate] = {}
    for cmd in src.commands:
        for part in split_commands(cmd.text):
            _one(cmd, part, src, declared, seen, result)
    result.candidates = list(seen.values())
    return result


def _declared_tools(src: Sources) -> list[str]:
    out = []
    for cmd in src.commands:
        for part in split_commands(cmd.text):
            try:
                out.append(_locate_tool(part)[1])
            except (_Skip, ValueError):
                pass
    return out


def _no(result: Classification, cmd: Command, part: str, reason: str) -> None:
    result.not_proposed.append(NotProposed(cmd.source, cmd.where, printable(part, 160), reason))


def _one(cmd: Command, part: str, src: Sources, declared: set[str], seen: dict[str, Candidate],
         result: Classification) -> None:
    if _is_quiet(part):
        return
    if _CONTROL_RE.search(part):
        return _no(result, cmd, part, "the command contains control characters")
    if "${{" in part or "$(" in part:
        return _no(result, cmd, part, "it uses a CI expression or command substitution the sandbox cannot resolve")
    if _has_shell_operator(part) or "||" in part:
        return _no(result, cmd, part, "it uses a pipe, redirect or fallback (`||`) that cannot be judged as one check")
    try:
        start, tool, sub = _locate_tool(part)
    except _Skip as exc:
        return _no(result, cmd, part, f"{exc}")
    except ValueError:
        return _no(result, cmd, part, "the command could not be read (unclosed quote)")
    spec = TOOLS.get(tool)
    if spec is None:
        return _no(result, cmd, part, f"tool `{printable(tool, 40)}` is not in the table of known tools")
    if spec.gives_way_to and spec.gives_way_to in declared:
        return _no(result, cmd, part, f"`{spec.gives_way_to}` is declared as well and takes precedence")
    if src.lock_packages is None or spec.package not in src.lock_packages:
        return _no(result, cmd, part, f"not in uv.lock: the VM would not install `{spec.package}`")
    check_id = FORMAT_ID if tool == "ruff" and sub == "format" else spec.check_id
    junit = tool == "pytest"
    run = _rewrite(part, start, tool, junit)
    cand = Candidate(check_id, run, tool, spec.package, cmd.source, cmd.where, spec.evidence,
                     "unit.xml" if junit else None, printable(part, 300))
    other = seen.get(check_id)
    if other is None:
        seen[check_id] = cand
    elif other.run != run:
        _no(result, cmd, part, f"the check id `{check_id}` is already taken by `{printable(other.original, 80)}` "
                               f"from {other.source}")
