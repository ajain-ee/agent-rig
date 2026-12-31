"""Cobertura coverage XML parser. Input is untrusted bytes."""

from __future__ import annotations

from defusedxml import ElementTree as SafeET

from harness.parsers.junit import MAX_REPORT_BYTES
from harness.verdict.types import Coverage, CoverageFile, Unparseable


def parse_cobertura(
    data: bytes, name: str = "coverage.xml", max_bytes: int = MAX_REPORT_BYTES
) -> Coverage | Unparseable:
    """Parse Cobertura bytes into per-file line coverage. Never raises.

    Line rate is computed from the line hits, not read from the (untrusted) attribute.
    """
    if len(data) > max_bytes:
        return Unparseable(name, f"report exceeds size cap of {max_bytes} bytes")
    try:
        root = SafeET.fromstring(data)
    except Exception as exc:
        return Unparseable(name, f"{type(exc).__name__}: {exc}")
    if root.tag != "coverage":
        return Unparseable(name, f"unexpected root element <{root.tag}>")

    hits: dict[str, dict[int, bool]] = {}
    for cls in root.iter("class"):
        filename = cls.get("filename")
        if not filename:
            return Unparseable(name, "class without a filename")
        lines = hits.setdefault(filename, {})
        for line in cls.iter("line"):
            try:
                number = int(line.get("number", ""))
                count = int(line.get("hits", ""))
            except ValueError:
                return Unparseable(name, f"non-integer line data in {filename}")
            lines[number] = lines.get(number, False) or count > 0

    files = []
    for path in sorted(hits):
        covered = tuple(sorted(n for n, ok in hits[path].items() if ok))
        uncovered = tuple(sorted(n for n, ok in hits[path].items() if not ok))
        total = len(covered) + len(uncovered)
        rate = len(covered) / total if total else 1.0
        files.append(CoverageFile(path, covered, uncovered, rate))
    return Coverage(tuple(files))
