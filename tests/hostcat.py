"""Test helpers for the host catalog (spec host-catalog): write an approved-host catalog, build a checked spec."""

from __future__ import annotations

from pathlib import Path

from harness.gate.prepare import PrepareSpec

ALL_HOSTS = ("pypi.org", "files.pythonhosted.org")


def approve(root: Path, *hosts: str, ecosystem: str = "python", extra: dict[str, str] | None = None) -> Path:
    """Write ``hosts.yaml`` under the store root ``root`` approving ``hosts`` (default: the two PyPI hosts)."""
    hosts = hosts or ALL_HOSTS
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    lines = ["version: 1", "hosts:"]
    for h in hosts:
        lines += [f"  - host: {h}", f"    ecosystem: {ecosystem}"]
        if extra and h in extra:
            lines.append(f"    risk: {extra[h]}")
    path = root / "hosts.yaml"
    path.write_text("\n".join(lines) + "\n")
    return path


def checked_spec(**kw) -> PrepareSpec:
    """A ``PrepareSpec`` marked as checked against the catalog: for tests of window mechanics, not of the catalog."""
    return PrepareSpec(hosts_checked=True, **kw)


def open_gate(root: Path, *hosts: str):
    """A ``HostGate`` over a store root whose catalog approves ``hosts`` (default: the two PyPI hosts)."""
    from harness.hosts import HostGate
    approve(root, *hosts)
    return HostGate(Path(root), "test-run")


def loaded(*hosts: str, path: str = "/store/hosts.yaml"):
    """An in-memory valid ``CatalogLoad`` approving ``hosts`` (default: the two PyPI hosts)."""
    from harness.hosts import CatalogLoad, Entry, HostCatalog
    return CatalogLoad(Path(path), HostCatalog(tuple(Entry(h, "python") for h in (hosts or ALL_HOSTS))))


def no_catalog(path: str = "/store/hosts.yaml"):
    from harness.hosts import NO_CATALOG, CatalogLoad
    return CatalogLoad(Path(path), None, NO_CATALOG, "the catalog file does not exist")
