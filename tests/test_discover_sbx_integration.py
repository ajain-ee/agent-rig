"""Real-VM test of `harness init --discover` (design D10). Opt in: HARNESS_SBX_TESTS=1, a stored model credential.

Not part of the default run: it creates real VMs and spends a few cents of model tokens.
"""

import io
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from conftest import commit_all, make_repo
from harness.discover.command import discover_command
from harness.injector.credential import CredentialError, load_token

pytestmark = pytest.mark.sbx

FIXTURE = Path(__file__).parent / "fixtures" / "uvproj"


def test_discover_on_a_small_fixture_with_a_real_vm(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_HOME", raising=False)      # conftest points it at a temp dir; use the real credential
    try:
        load_token()
    except CredentialError:
        pytest.skip("no model credential stored (`harness credential set`)")
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE, repo)
    (repo / "Justfile").write_text("test:\n  uv run pytest\n")
    make_repo(repo, {}, commit=False)
    commit_all(repo)
    out = io.StringIO()
    code = discover_command(out, cwd=repo, budget=1.0, store_root=tmp_path / "store")
    text = out.getvalue()
    assert code == 0, text
    assert "proposed .harness.yaml" in text and "id: unit" in text
