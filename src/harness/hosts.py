"""The host catalog: the organisation's list of hosts a install window may open for (spec host-catalog, host-queue).

``$HARNESS_HOME/hosts.yaml`` is a host-level file. No repository file, policy key or argument names it. A host the
policy lists is approved only when the catalog lists the same string (exact, case-insensitive; design D2). No catalog
means no host is approved: there is no fallback. A denial is recorded in ``hosts/pending.jsonl`` for the policy owner,
and the queue is never read when deciding anything.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from . import policy as policy_mod, safefs
from .repo_scan import printable

CATALOG_FILE = "hosts.yaml"
QUEUE_DIR = "hosts"
QUEUE_REL = f"{QUEUE_DIR}/pending.jsonl"
MAX_CATALOG_BYTES = 64 * 1024
VERSION = 1
RISKS = ("multi-tenant",)
ECOSYSTEM_PLACEHOLDER = "<ecosystem>"

# Reason codes: what a denial says about the catalog.
NOT_IN_CATALOG, NO_CATALOG, CATALOG_INVALID = "not-in-catalog", "no-catalog", "catalog-invalid"

# Hosts the sandbox kit keeps reachable after a window closes; the catalog cannot change them (S10 spike, sbx 0.57).
KIT_HOSTS = ("api.anthropic.com", "claude.com", "platform.claude.com", "bridge.claudeusercontent.com",
             "downloads.claude.ai", "mcp-proxy.anthropic.com", "deb.debian.org:80", "dhi.io:80")

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_NAME = rf"{_LABEL}(?:\.{_LABEL})*"
_PORT = r"(?::([0-9]{1,5}))?"
_PLAIN_RE = re.compile(rf"^{_NAME}{_PORT}$")
_WILD_RE = re.compile(rf"^\*\.{_LABEL}(?:\.{_LABEL})+{_PORT}$")
_ECOSYSTEM_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,39}$")
_TOP_KEYS = ("version", "hosts")
_ENTRY_KEYS = ("host", "ecosystem", "risk")


@dataclass(frozen=True)
class Entry:
    host: str
    ecosystem: str
    risk: str | None = None


@dataclass(frozen=True)
class HostCatalog:
    entries: tuple[Entry, ...] = ()

    def lookup(self, host: str) -> Entry | None:
        want = host.lower()
        for e in self.entries:
            if e.host == want:
                return e
        return None

    def approves(self, host: str) -> bool:
        return self.lookup(host) is not None


@dataclass(frozen=True)
class CatalogLoad:
    """The outcome of reading the catalog. ``catalog`` is set only when the file is valid."""

    path: Path
    catalog: HostCatalog | None = None
    reason: str | None = None          # NO_CATALOG or CATALOG_INVALID when ``catalog`` is None
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.catalog is not None

    def approves(self, host: str) -> bool:
        return self.catalog is not None and self.catalog.approves(host)


def catalog_path(store_root: Path) -> Path:
    return Path(store_root) / CATALOG_FILE


def _host_error(host: Any) -> str | None:
    if not isinstance(host, str) or not host:
        return "expected a non-empty string"
    if host != host.lower():
        return "must be lowercase"
    if host.endswith("."):
        return "must not end with a dot"
    if "*" in host:
        if not host.startswith("*."):
            return "a wildcard is allowed only as a leading `*.`"
        if not _WILD_RE.fullmatch(host):
            return "a wildcard needs a name of at least two labels after `*.` (for example `*.gradle.org`)"
    elif not _PLAIN_RE.fullmatch(host):
        return "expected a host name, optionally with :port"
    m = re.search(r":([0-9]+)$", host)
    if m and not 1 <= int(m.group(1)) <= 65535:
        return "the port must be between 1 and 65535"
    return None


def parse_catalog(data: Any) -> HostCatalog:
    """Validate parsed YAML. Raises ``ValueError`` naming the key or entry at fault."""
    if not isinstance(data, dict):
        raise ValueError("the file must be a mapping with `version` and `hosts`")
    for key in data:
        if key not in _TOP_KEYS:
            raise ValueError(f"unknown key `{printable(key, 40)}` (allowed: {', '.join(_TOP_KEYS)})")
    if "version" not in data:
        raise ValueError("`version` is missing (supported: 1)")
    if data["version"] != VERSION or isinstance(data["version"], bool):
        raise ValueError(f"`version` {printable(data['version'], 20)} is not supported (supported: {VERSION})")
    hosts = data.get("hosts")
    if not isinstance(hosts, list):
        raise ValueError("`hosts` must be a list")
    names = [r["host"].lower() for r in hosts if isinstance(r, dict) and isinstance(r.get("host"), str)]
    for i, raw in enumerate(hosts):                    # duplicates first: `PyPI.org` and `pypi.org` are one host
        if isinstance(raw, dict) and isinstance(raw.get("host"), str) and names.count(raw["host"].lower()) > 1:
            raise ValueError(f"hosts[{i}].host: duplicate host `{printable(raw['host'], 80)}`")
    seen: set[str] = set()
    entries: list[Entry] = []
    for i, raw in enumerate(hosts):
        where = f"hosts[{i}]"
        if not isinstance(raw, dict):
            raise ValueError(f"{where}: expected a mapping with `host` and `ecosystem`")
        for key in raw:
            if key not in _ENTRY_KEYS:
                raise ValueError(f"{where}: unknown key `{printable(key, 40)}` (allowed: {', '.join(_ENTRY_KEYS)})")
        host = raw.get("host")
        if not isinstance(host, str) or not host:
            raise ValueError(f"{where}.host: expected a non-empty string")
        if host.lower() in seen:
            raise ValueError(f"{where}.host: duplicate host `{printable(host, 80)}`")
        seen.add(host.lower())
        problem = _host_error(host)
        if problem:
            raise ValueError(f"{where}.host `{printable(host, 80)}`: {problem}")
        eco = raw.get("ecosystem")
        if eco is None:
            raise ValueError(f"{where} (`{host}`): `ecosystem` is missing")
        if not isinstance(eco, str) or not _ECOSYSTEM_RE.fullmatch(eco):
            raise ValueError(f"{where}.ecosystem: expected a lowercase label such as `python`")
        risk = raw.get("risk")
        if risk is not None and risk not in RISKS:
            raise ValueError(f"{where}.risk: `{printable(risk, 40)}` is not allowed (allowed: {', '.join(RISKS)})")
        entries.append(Entry(host, eco, risk))
    return HostCatalog(tuple(entries))


def _read_bytes(root: Path, rel: str, cap: int | None) -> bytes:
    path = safefs.safe_path(root, rel)                 # refuses a symlink
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise safefs.UnsafePathError(f"not a regular file: {path}")
        return fh.read() if cap is None else fh.read(cap + 1)


def load_catalog(store_root: Path) -> CatalogLoad:
    """Read ``hosts.yaml`` under the store root. A missing, unreadable or invalid file approves nothing."""
    root = Path(store_root)
    path = catalog_path(root)
    try:
        raw = _read_bytes(root, CATALOG_FILE, MAX_CATALOG_BYTES)
    except FileNotFoundError:
        return CatalogLoad(path, None, NO_CATALOG, "the catalog file does not exist")
    except (OSError, safefs.UnsafePathError) as exc:
        return CatalogLoad(path, None, CATALOG_INVALID, f"the catalog file cannot be read: {printable(exc, 200)}")
    if len(raw) > MAX_CATALOG_BYTES:
        return CatalogLoad(path, None, CATALOG_INVALID, f"the catalog file is over {MAX_CATALOG_BYTES} bytes")
    try:
        data = policy_mod.parse_yaml(raw)
    except policy_mod.PolicyYAMLError as exc:
        return CatalogLoad(path, None, CATALOG_INVALID, f"the catalog file is not valid YAML: {printable(exc, 200)}")
    try:
        return CatalogLoad(path, parse_catalog(data))
    except ValueError as exc:
        return CatalogLoad(path, None, CATALOG_INVALID, f"the catalog file is invalid: {exc}")


def writable_by_others(path: Path) -> bool:
    try:
        return bool(os.lstat(path).st_mode & (stat.S_IWGRP | stat.S_IWOTH))
    except OSError:
        return False


def snippet(hosts: Iterable[str], path: Path) -> str:
    """The exact YAML to add for ``hosts``. The ecosystem is a placeholder the reader must replace."""
    lines = [f"# {path}: replace {ECOSYSTEM_PLACEHOLDER} with a label such as python, go or java"]
    if not Path(path).exists():
        lines += [f"version: {VERSION}", "hosts:"]
    for host in hosts:
        lines += [f"  - host: {host.lower()}", f"    ecosystem: {ECOSYSTEM_PLACEHOLDER}"]
    return "\n".join(lines)


def unapproved(hosts: Sequence[str], load: CatalogLoad) -> tuple[str, ...]:
    return tuple(h for h in hosts if not load.approves(h))


# -- the denial ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Denial:
    hosts: tuple[str, ...]
    reason: str                 # NOT_IN_CATALOG, NO_CATALOG or CATALOG_INVALID
    path: Path
    detail: str
    snippet: str
    queue_note: str | None = None

    def message(self) -> str:
        why = {NOT_IN_CATALOG: f"the catalog at {self.path} does not list them",
               NO_CATALOG: f"there is no catalog at {self.path}",
               CATALOG_INVALID: f"the catalog at {self.path} cannot be used ({self.detail})"}[self.reason]
        text = (f"hosts not approved by the host catalog: {', '.join(self.hosts)}; {why}. "
                f"No network window was opened. The policy owner adds them to the catalog:\n{self.snippet}")
        if self.queue_note:
            text += f"\n(note: {self.queue_note})"
        return text


# -- the queue -------------------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def record_denials(store_root: Path, hosts: Sequence[str], *, run_id: str, recipe_digest: str, reason: str,
                   now: Callable[[], datetime] = _now) -> str | None:
    """Append one line per host to the queue. Returns a note when it could not, and never raises."""
    root = Path(store_root)
    try:
        safefs.make_dir(root, QUEUE_DIR, exclusive=False)
        ts = now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        for host in hosts:
            line = json.dumps({"host": host, "run_id": run_id, "recipe_digest": recipe_digest, "reason": reason,
                               "ts": ts}, ensure_ascii=False, separators=(",", ":")) + "\n"
            safefs.append_text(root, QUEUE_REL, line)
    except (OSError, safefs.UnsafePathError) as exc:
        return f"the denied-host queue was not updated: {printable(exc, 160)}"
    return None


@dataclass(frozen=True)
class PendingRow:
    host: str
    count: int
    first: str
    last: str
    run_id: str


@dataclass(frozen=True)
class Pending:
    rows: tuple[PendingRow, ...] = ()
    skipped: int = 0
    error: str | None = None


def read_pending(store_root: Path) -> Pending:
    """Aggregate the queue per host, most recently seen first. A bad line is skipped and counted."""
    root = Path(store_root)
    try:
        raw = _read_bytes(root, QUEUE_REL, None)
    except FileNotFoundError:
        return Pending()
    except (OSError, safefs.UnsafePathError) as exc:
        return Pending(error=f"the queue cannot be read: {printable(exc, 160)}")
    agg: dict[str, dict] = {}
    skipped = 0
    for line in raw.decode("utf-8", "replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if not (isinstance(rec, dict) and all(isinstance(rec.get(k), str) and rec.get(k)
                                              for k in ("host", "run_id", "ts"))):
            skipped += 1
            continue
        a = agg.setdefault(rec["host"], {"count": 0, "first": rec["ts"], "last": rec["ts"], "run": rec["run_id"]})
        a["count"] += 1
        if rec["ts"] < a["first"]:
            a["first"] = rec["ts"]
        if rec["ts"] >= a["last"]:
            a["last"], a["run"] = rec["ts"], rec["run_id"]
    rows = sorted((PendingRow(h, a["count"], a["first"], a["last"], a["run"]) for h, a in agg.items()),
                  key=lambda r: (r.last, r.host), reverse=True)
    return Pending(tuple(rows), skipped)


def render_pending(p: Pending) -> str:
    lines: list[str] = []
    if p.error:
        lines.append(printable(p.error, 300))
    if not p.rows and not p.error:
        lines.append("no hosts are waiting for approval")
    elif p.rows:
        lines.append(f"hosts waiting for the policy owner ({len(p.rows)}), most recently seen first:")
        for r in p.rows:
            lines.append(f"  {printable(r.host, 120)}  denied {r.count}x  first {printable(r.first, 40)}  "
                         f"last {printable(r.last, 40)}  latest run {printable(r.run_id, 60)}")
    if p.skipped:
        lines.append(f"{p.skipped} line(s) in the queue were not valid records and were skipped")
    return "\n".join(lines) + "\n"


# -- the gate --------------------------------------------------------------------------------------------------

class HostGate:
    """Approves the hosts of one environment spec against the catalog, and records a denial.

    Built from a run. It reads the catalog each time it is asked (so a mid-run change is seen) and only when a
    window would open, because the caller asks only then.
    """

    def __init__(self, store_root: Path, run_id: str = "", log: Callable[..., None] | None = None):
        self.store_root, self.run_id, self._log = Path(store_root), run_id, log

    @classmethod
    def for_run(cls, run) -> "HostGate":
        return cls(run.root, getattr(run, "run_id", ""), getattr(run, "log", None))

    def check(self, hosts: Sequence[str], recipe_digest: str = "") -> Denial | None:
        """None when every host is approved, else the denial (already recorded and logged)."""
        load = load_catalog(self.store_root)
        missing = unapproved(hosts, load)
        if not missing:
            return None
        reason = load.reason or NOT_IN_CATALOG
        note = record_denials(self.store_root, missing, run_id=self.run_id, recipe_digest=recipe_digest,
                              reason=reason)
        if self._log is not None:
            self._log("hosts.denied", hosts=list(missing), reason=reason, catalog=str(load.path))
        return Denial(missing, reason, load.path, load.detail, snippet(missing, load.path), note)
