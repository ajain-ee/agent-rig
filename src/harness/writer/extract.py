"""Extract the writer's patch (design D2).

Runs the S5 extraction script in the VM against the host-recorded baseline commit (not ``HEAD``), writes the
result to a file in the VM and reads that one file out through the adapter's verified ``copy_out_file``.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from ..gate.intake import EXTRACT_SCRIPT, KIND_SIZE, MAX_PATCH_BYTES, PatchRejected, extract_command
from ..sandbox.base import SandboxAdapter, SandboxError
from ..verdict.types import RunState
from .vm import WriterVM

PATCH_DIR = "/tmp"
PATCH_NAME = "harness-patch.diff"
EXTRACT_TIMEOUT_S = 300.0


class ExtractError(SandboxError):
    """The patch could not be extracted (a fault on our side or a dead VM; maps to ``ESCALATE(infra)``)."""


def extract_patch(adapter: SandboxAdapter, vm: WriterVM, *, timeout: float = EXTRACT_TIMEOUT_S) -> bytes:
    """The patch for everything changed since the baseline commit, untracked files included.

    Raises :class:`ExtractError`, or :class:`PatchRejected` (kind ``size``) for a patch over the intake cap.
    """
    extract_command(vm.baseline_sha)                       # validates the SHA
    target = f"{PATCH_DIR}/{PATCH_NAME}"
    script = f'rm -f {target}; ( {EXTRACT_SCRIPT} ) > {target}'
    res = adapter.exec(vm.handle, ["sh", "-c", script, "sh", vm.baseline_sha], timeout=timeout,
                       workdir=vm.workdir)
    if res.run_state is not RunState.EXITED or res.exit_code != 0:
        tail = res.stderr_text.strip()[-300:]
        raise ExtractError(f"patch extraction failed ({res.run_state.value}, exit {res.exit_code}): {tail}".strip())
    with tempfile.TemporaryDirectory(prefix="harness-extract-") as scratch:
        got = adapter.copy_out_file(vm.handle, PATCH_DIR, PATCH_NAME, scratch=Path(scratch), max_bytes=MAX_PATCH_BYTES)
    if got.data is None:
        if "over the" in got.reason:
            raise PatchRejected(f"patch is larger than {MAX_PATCH_BYTES // (1024 * 1024)} MiB", KIND_SIZE)
        raise ExtractError(f"cannot read the patch out of the VM: {got.reason}")
    return got.data
