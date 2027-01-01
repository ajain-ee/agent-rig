"""Create and prepare the writer VM (design D1, D3).

    host tree + local .git -> copy in -> install window (same as the gate) -> revoke -> restart
        -> probe the injector again -> writer starts

The VM is destroyed when the block ends. Callers stop the injector afterwards.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterator

from ..gate.prepare import install_excerpt, prepare
from ..hosts import HostGate
from ..recipe import RecipeError, build_spec
from ..policy import Policy
from ..sandbox.base import SandboxAdapter, SandboxError, SandboxHandle, sandbox_name, sandbox_session
from ..gate.intake import PatchRejected
from .tree import WriterTreeError, writer_tree

VM_DIR = "/work"
WRITER_ROLE = "writer"


class WriterSetupError(SandboxError):
    """The writer VM could not be made ready (maps to ``ESCALATE(infra)``)."""


@dataclass(frozen=True)
class WriterVM:
    handle: SandboxHandle        # the VM after any restart
    baseline_sha: str            # the host-recorded local commit (extraction base)
    workdir: str = VM_DIR


@contextmanager
def writer_vm(adapter: SandboxAdapter, run, policy: Policy, injector, repo: Path) -> Iterator[WriterVM]:
    """Yield a ready writer VM. Raises :class:`WriterSetupError` or an adapter/injector error (all infra)."""
    with ExitStack() as stack:
        try:
            tree = stack.enter_context(writer_tree(Path(repo), run.base_sha))
        except (WriterTreeError, PatchRejected) as exc:       # only the build is converted, never the caller's body
            raise WriterSetupError(f"cannot build the writer's tree from {run.base_sha[:12]}: {exc}") from exc
        name = sandbox_name(run.run_id, WRITER_ROLE)
        with sandbox_session(adapter, name, network_allow=[injector.network_rule], agent="claude") as handle:
            try:
                spec = build_spec(policy, repo, run.base_sha, hosts=HostGate.for_run(run), vm_dir=VM_DIR)
            except RecipeError as exc:
                raise WriterSetupError(f"the recipe cannot be used: {exc.reason}") from exc
            prep = prepare(adapter, handle, tree.path, spec, emit=getattr(run, "log", None))
            if hasattr(run, "log"):
                run.log("writer.vm", recipe_digest=spec.digest, image_identity=prep.image_identity)
            if not prep.install_ok:
                raise WriterSetupError(
                    f"the writer's install failed: {install_excerpt(prep.install, prep.blocked_hosts)}")
            injector.probe(adapter, prep.handle)          # the rule must have survived the restart (spike E)
            yield WriterVM(prep.handle, tree.baseline_sha, spec.workdir)


def ensure_ready(adapter: SandboxAdapter, vm: WriterVM, injector, closed_hosts, log=None) -> WriterVM:
    """Between sessions: accept an idle restart of the writer VM, after re-proving what a restart could undo.

    The VM auto-stops while the gate runs and the next ``exec`` starts it again with a new boot id. If the id is
    unchanged nothing else runs. If it changed, the injector must still answer from inside the VM and every install
    host must still be unreachable (the window was closed before the first session). Raises :class:`SandboxError`
    (``InjectorUnreachable`` or :class:`WriterSetupError`) otherwise; the loop ends the run ``ESCALATE(infra)``.
    """
    new = adapter.reattach(vm.handle)
    if new == vm.handle:
        return vm
    injector.probe(adapter, new)
    for host in closed_hosts:
        if adapter.reachable(new, host):
            raise WriterSetupError(f"after the writer VM restarted, the install host {host} is reachable: "
                                   "the network window is not closed")
    if log is not None:
        log("writer.reattached", name=new.name, old_boot_id=vm.handle.boot_id, boot_id=new.boot_id,
            hosts_checked=list(closed_hosts))
    return replace(vm, handle=new)
