"""Secret scan of a patch with gitleaks (design D11).

Only descriptions leave this module (``<rule> at <path>:<line>``), never a secret value.
A finding counts only if the same secret is not already in the base version of that file.
Not yet run against a real gitleaks binary: the report shape is the documented JSON list
(``RuleID``, ``File``, ``StartLine``, ``Secret``).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

SCAN_TIMEOUT = 300.0


class ScanError(Exception):
    pass


@dataclass(frozen=True)
class Leak:
    rule: str
    path: str
    line: int
    fingerprint: str   # sha256 of the secret, in memory only; never logged


Scanner = Callable[[Mapping[str, bytes]], list[Leak]]


def gitleaks_scanner(binary: str | None = None, *, timeout: float = SCAN_TIMEOUT) -> Scanner | None:
    """A scanner over the ``gitleaks`` binary, or None if it is not installed."""
    exe = binary or shutil.which("gitleaks")
    if not exe:
        return None

    def scan(files: Mapping[str, bytes]) -> list[Leak]:
        if not files:
            return []
        with tempfile.TemporaryDirectory(prefix="harness-leaks-") as tmp:
            root = Path(tmp) / "src"
            for rel, data in files.items():
                dest = root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            report = Path(tmp) / "report.json"
            try:
                proc = subprocess.run(
                    [exe, "detect", "--no-git", "--source", str(root), "--report-format", "json",
                     "--report-path", str(report), "--no-banner", "--exit-code", "0"],
                    capture_output=True, timeout=timeout, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ScanError(f"gitleaks did not run: {exc}") from exc
            if proc.returncode != 0:
                tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
                raise ScanError(f"gitleaks exited {proc.returncode}: {tail[0][:200]}")
            if not report.exists():
                return []
            try:
                rows = json.loads(report.read_text() or "[]") or []
                leaks = []
                for row in rows:
                    rel = Path(str(row["File"])).resolve().relative_to(root.resolve()).as_posix()
                    leaks.append(Leak(str(row["RuleID"]), rel, int(row.get("StartLine", 0)),
                                      hashlib.sha256(str(row.get("Secret", "")).encode()).hexdigest()))
                return leaks
            except (ValueError, KeyError, TypeError) as exc:
                raise ScanError(f"unreadable gitleaks report: {exc}") from exc

    return scan


def new_secrets(scanner: Scanner, new_files: Mapping[str, bytes],
                old_files: Mapping[str, bytes]) -> list[str]:
    """Descriptions of secrets present in ``new_files`` but not already in the same file at base."""
    before = {(leak.path, leak.rule, leak.fingerprint) for leak in scanner(old_files)}
    found = [leak for leak in scanner(new_files) if (leak.path, leak.rule, leak.fingerprint) not in before]
    return [f"{leak.rule} at {leak.path}:{leak.line}" for leak in sorted(found, key=lambda x: (x.path, x.line, x.rule))]
