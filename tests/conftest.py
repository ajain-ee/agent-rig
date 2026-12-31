import os
import subprocess
from pathlib import Path

import pytest

_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=_ENV).stdout.strip()


def make_repo(path: Path, files: dict[str, str | bytes] | None = None, *, commit: bool = True) -> Path:
    """Create a throwaway git repo with ``files`` committed. Returns the repo path."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    write_files(path, files or {})
    if commit:
        commit_all(path)
    return path


def write_files(repo: Path, files: dict[str, str | bytes]) -> None:
    for name, content in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content)


def commit_all(repo: Path, msg: str = "c") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


def make_patch(tmp_path, repo, base_sha, edit, name="work"):
    """Clone ``repo``, let ``edit(path)`` change the clone, and extract the patch as the writer VM would."""
    from harness.gate.intake import extract_command
    work = tmp_path / name
    subprocess.run(["git", "clone", "-q", str(repo), str(work)], check=True, env=_ENV)
    edit(work)
    return subprocess.run(extract_command(base_sha), cwd=work, capture_output=True, check=True, env=_ENV).stdout


@pytest.fixture
def repo_factory(tmp_path):
    counter = {"n": 0}

    def factory(files=None, *, commit=True) -> Path:
        counter["n"] += 1
        return make_repo(tmp_path / f"repo{counter['n']}", files, commit=commit)

    return factory


@pytest.fixture(autouse=True)
def harness_home(tmp_path, monkeypatch):
    """Never touch the real ~/.harness in tests."""
    home = tmp_path / "harness-home"
    monkeypatch.setenv("HARNESS_HOME", str(home))
    return home


def pytest_collection_modifyitems(config, items):
    """`sbx` tests create real VMs, so they are opt-in (design D10)."""
    import shutil
    if os.environ.get("HARNESS_SBX_TESTS") == "1" and shutil.which("sbx"):
        return
    skip = pytest.mark.skip(reason="needs `sbx` on PATH and HARNESS_SBX_TESTS=1")
    for item in items:
        if "sbx" in item.keywords:
            item.add_marker(skip)
