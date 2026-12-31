"""Read the commands a repo declares, from the base commit only (spec check-discovery, design D3).

Sources: ``Justfile``, ``Makefile``, ``.github/workflows/*.yml|yaml`` (``run:`` steps), ``tox.ini`` (``commands``),
``.pre-commit-config.yaml`` (local hook ``entry``). Parsing is heuristic and line-based: whatever it cannot read
becomes a note, never an error. File text is untrusted: names are shown through ``printable``.
"""

from __future__ import annotations

import configparser
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import yaml

from .. import gitutil
from ..repo_scan import MAX_FILE_BYTES, printable

MAX_SOURCE_FILES = 20
MAX_TEXT = 2000                     # characters of one command kept for display
SOURCE_ORDER = ("Justfile", "Makefile", "workflow", "tox.ini", ".pre-commit-config.yaml")
_RECIPE_RE = re.compile(r"^@?([A-Za-z_][A-Za-z0-9_-]*)(?:\s+[^:=]*)?:(?!=)")
_TARGET_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*)\s*:(?![=:])")
_SKIP_HEADS = frozenset({"echo", "printf", "set", "cd", "export", "@echo"})
_ROOT_FILES = {"Justfile": "Justfile", "justfile": "Justfile", "Makefile": "Makefile", "tox.ini": "tox.ini",
               ".pre-commit-config.yaml": ".pre-commit-config.yaml"}


@dataclass(frozen=True)
class Command:
    """One command line found in a source file."""
    source: str                     # the file, printable
    where: str                      # recipe, step or hook, printable
    text: str                       # the command as written (raw: it may become a check)


@dataclass(frozen=True)
class Unread:
    source: str
    where: str
    text: str
    reason: str


@dataclass
class Sources:
    commands: list[Command] = field(default_factory=list)
    unread: list[Unread] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)          # files actually read
    texts: dict[str, str] = field(default_factory=dict)     # raw text by file, for the registry and install guards
    lock_packages: frozenset[str] | None = None             # None: no readable uv.lock


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT]


def _logical_lines(lines: list[str]) -> list[str]:
    """Join backslash continuations."""
    out, buf = [], ""
    for raw in lines:
        if raw.rstrip().endswith("\\"):
            buf += raw.rstrip()[:-1] + " "
            continue
        out.append(buf + raw)
        buf = ""
    if buf:
        out.append(buf)
    return out


def _strip_prefix(line: str) -> str:
    return line.strip().lstrip("@-+").strip()


def _add(src: Sources, file: str, where: str, text: str) -> None:
    text = text.strip()
    if not text or text.startswith("#"):
        return
    head = text.split(None, 1)[0]
    if head in _SKIP_HEADS:
        return
    src.commands.append(Command(printable(file, 80), printable(where, 120), _clip(text)))


def _justfile(src: Sources, file: str, text: str) -> None:
    recipe = None
    for line in _logical_lines(text.splitlines()):
        if not line.strip() or line.lstrip().startswith("#") and not line[0].isspace():
            continue
        if line[0] in " \t":
            if recipe is not None:
                _add(src, file, f"recipe {recipe}", _strip_prefix(line))
            continue
        m = _RECIPE_RE.match(line)
        recipe = m.group(1) if m else None


def _makefile(src: Sources, file: str, text: str) -> None:
    target = None
    for line in _logical_lines(text.splitlines()):
        if line.startswith("\t"):
            if target is not None:
                _add(src, file, f"target {target}", _strip_prefix(line))
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _TARGET_RE.match(line)
        target = m.group(1) if m and not m.group(1).startswith(".") else None


def _workflow(src: Sources, file: str, text: str) -> None:
    try:
        doc = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        src.unread.append(Unread(printable(file, 80), "the file", "", f"not valid YAML ({printable(exc, 80)})"))
        return
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict):
        return
    for job, body in jobs.items():
        steps = body.get("steps") if isinstance(body, dict) else None
        for i, step in enumerate(steps if isinstance(steps, list) else []):
            if not isinstance(step, dict) or not isinstance(step.get("run"), str):
                continue
            label = step.get("name") if isinstance(step.get("name"), str) else f"step {i + 1}"
            for line in _logical_lines(step["run"].splitlines()):
                _add(src, file, f"job {job}, {label}", line)


def _tox(src: Sources, file: str, text: str) -> None:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        src.unread.append(Unread(printable(file, 80), "the file", "", f"not readable ({printable(exc, 80)})"))
        return
    for section in parser.sections():
        for line in _logical_lines(parser.get(section, "commands", fallback="").splitlines()):
            _add(src, file, f"[{section}]", re.sub(r"\{posargs[^}]*\}", "", _strip_prefix(line)))


def _precommit(src: Sources, file: str, text: str) -> None:
    try:
        doc = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        src.unread.append(Unread(printable(file, 80), "the file", "", f"not valid YAML ({printable(exc, 80)})"))
        return
    for repo in (doc.get("repos") if isinstance(doc, dict) else None) or []:
        for hook in (repo.get("hooks") if isinstance(repo, dict) else None) or []:
            if not isinstance(hook, dict) or not isinstance(hook.get("id"), str):
                continue
            hid = hook["id"]
            entry = hook.get("entry")
            if isinstance(entry, str) and entry.strip():
                args = hook.get("args")
                extra = " ".join(a for a in args if isinstance(a, str)) if isinstance(args, list) else ""
                _add(src, file, f"hook {hid}", f"{entry} {extra}".strip())
            else:
                src.unread.append(Unread(printable(file, 80), f"hook {hid}", "",
                                         "a remote hook: its command lives in another repository"))


def _lock_packages(data: bytes) -> frozenset[str] | None:
    try:
        doc = tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    return frozenset(_norm(str(p.get("name", ""))) for p in doc.get("package") or [] if isinstance(p, dict))


def read_sources(root: Path, base_sha: str) -> Sources:
    """Everything the base commit declares. Never raises for unreadable content; a git failure becomes a note."""
    src = Sources()
    try:
        items, truncated = gitutil.list_tree(root, base_sha)
    except gitutil.GitError as exc:
        src.notes.append(f"the commit tree could not be listed: {printable(exc)}")
        return src
    if truncated:
        src.notes.append("the tree listing was cut short; some sources may be missing")
    by_path = {i.path: i for i in items}

    def regular(path: str):
        it = by_path.get(path)
        return it if it is not None and it.type == "blob" and it.mode in ("100644", "100755") else None

    wanted: list[tuple[str, str]] = []       # (path, kind)
    for name, kind in _ROOT_FILES.items():
        if regular(name):
            wanted.append((name, kind))
    for path in sorted(by_path):
        p = PurePosixPath(path)
        if p.parent == PurePosixPath(".github/workflows") and p.suffix in (".yml", ".yaml") and regular(path):
            wanted.append((path, "workflow"))
    wanted.sort(key=lambda w: (SOURCE_ORDER.index(w[1]), w[0]))

    lock = regular("uv.lock")
    if lock is not None:
        try:
            if gitutil.blob_size(root, lock.sha) <= MAX_FILE_BYTES:
                src.lock_packages = _lock_packages(gitutil.cat_blob(root, lock.sha))
        except gitutil.GitError:
            pass

    parsers = {"Justfile": _justfile, "Makefile": _makefile, "workflow": _workflow, "tox.ini": _tox,
               ".pre-commit-config.yaml": _precommit}
    for n, (path, kind) in enumerate(wanted):
        shown = printable(path, 120)
        if n >= MAX_SOURCE_FILES:
            src.notes.append(f"{shown} not read: the limit of {MAX_SOURCE_FILES} source files was reached")
            continue
        item = by_path[path]
        try:
            if gitutil.blob_size(root, item.sha) > MAX_FILE_BYTES:
                src.notes.append(f"{shown} not read: larger than {MAX_FILE_BYTES // 1024} KiB")
                continue
            text = gitutil.cat_blob(root, item.sha).decode("utf-8", "replace")
        except gitutil.GitError as exc:
            src.notes.append(f"{shown} not read: {printable(exc)}")
            continue
        src.files.append(shown)
        src.texts[path] = text
        parsers[kind](src, path, text)
    return src
