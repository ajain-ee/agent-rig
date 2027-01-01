"""The ``sbx`` implementation of the sandbox adapter (design D1 to D8).

Tested against ``sbx`` v0.57.0. Every call goes through a :class:`Runner`, so
unit tests drive it with scripted output and no VM.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Sequence

from ..verdict.types import RunState
from . import transfer
from .base import (
    DEFAULT_AGENT, Capability, CopyError, EventSink, ExecResult, FileResult, PolicyEntry, ProcResult,
    Runner, SandboxError, SandboxHandle, SandboxState, UnsafeFileError, validate_agent, validate_name,
)

TESTED_VERSION = (0, 57, 0)
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
_BOOT_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

DEFAULT_STREAM_CAP = 8 * 1024 * 1024
CREATE_TIMEOUT = 600.0  # the first image pull takes minutes
CALL_TIMEOUT = 60.0
PROBE_TIMEOUT = 30.0
HARD_DEADLINE_SLACK = 10.0
TIMEOUT_EXIT_CODES = frozenset({124, 137})  # timeout(1): TERM worked / needed -k KILL

CAPABILITIES = frozenset({
    Capability.OWN_KERNEL, Capability.DOCKER_INSIDE,
    Capability.EGRESS_ALLOWLIST, Capability.PER_SANDBOX_NETWORK,
})


class SubprocessRunner:
    """Real runner: separate pipes read concurrently, capped, never blocking the child."""

    def run(self, argv: Sequence[str], *, input: bytes | None = None,
            timeout: float | None = None, max_bytes: int | None = None) -> ProcResult:
        try:
            proc = subprocess.Popen(list(argv), stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            raise SandboxError(f"cannot run {argv[0]!r}: {exc}") from exc

        out, err = _Capture(max_bytes), _Capture(max_bytes)
        threads = [threading.Thread(target=out.drain, args=(proc.stdout,), daemon=True),
                   threading.Thread(target=err.drain, args=(proc.stderr,), daemon=True)]
        if input is not None:
            threads.append(threading.Thread(target=_feed, args=(proc.stdin, input), daemon=True))
        for t in threads:
            t.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait()
        for t in threads:
            t.join(timeout=5)
        return ProcResult(None if timed_out else proc.returncode, out.data(), err.data(),
                          out.truncated or err.truncated, timed_out)


class _Capture:
    def __init__(self, cap: int | None):
        self._cap = cap
        self._buf = bytearray()
        self.truncated = False

    def drain(self, stream) -> None:
        try:
            while chunk := stream.read(1 << 16):
                room = None if self._cap is None else self._cap - len(self._buf)
                if room is None or room >= len(chunk):
                    self._buf += chunk
                else:
                    if room > 0:
                        self._buf += chunk[:room]
                    self.truncated = True  # keep reading so the child never blocks
        except (OSError, ValueError):
            pass

    def data(self) -> bytes:
        return bytes(self._buf)


def _feed(stream, data: bytes) -> None:
    try:
        stream.write(data)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").strip()


def _not_found(result: ProcResult) -> bool:
    return result.returncode == 1 and b"not found" in result.stderr


class SbxAdapter:
    """Sandbox adapter over the ``sbx`` CLI."""

    def __init__(self, runner: Runner | None = None, *, sbx: str = "sbx",
                 clock: Callable[[], float] = time.monotonic,
                 on_event: EventSink | None = None,
                 stream_cap: int = DEFAULT_STREAM_CAP):
        self._runner: Runner = runner or SubprocessRunner()
        self._sbx = sbx
        self._clock = clock
        self._emit = on_event or (lambda event, **fields: None)
        self._cap = stream_cap

    # -- plumbing -----------------------------------------------------------------

    def _call(self, *args: str, input: bytes | None = None, timeout: float | None = CALL_TIMEOUT,
              max_bytes: int | None = None) -> ProcResult:
        return self._runner.run([self._sbx, "--no-input", *args], input=input, timeout=timeout,
                                max_bytes=max_bytes if max_bytes is not None else self._cap)

    @staticmethod
    def _name(handle: SandboxHandle | str) -> str:
        return handle if isinstance(handle, str) else handle.name

    def tool_version(self) -> str:
        """The ``sbx`` version line, for the baseline cache key. Empty if unreadable."""
        try:
            res = self._call("version", timeout=30)
        except SandboxError:
            return ""
        return _text(res.stdout).splitlines()[0] if res.returncode == 0 and res.stdout.strip() else ""

    def capabilities(self) -> frozenset[Capability]:
        return CAPABILITIES

    # -- lifecycle ----------------------------------------------------------------

    def create(self, name: str, *, network_allow: Sequence[str] = (),
               agent: str = DEFAULT_AGENT) -> SandboxHandle:
        validate_name(name)
        validate_agent(agent)                       # before any `sbx` call: no kit references
        self._emit("sandbox.creating", name=name, agent=agent)  # written before the VM exists (design D6)
        if self.state(name) is not SandboxState.MISSING:
            # Never touch a VM we did not create: not even to clean up after a failure.
            raise SandboxError(f"sandbox {name} already exists; refusing to reuse or remove it")
        try:
            res = self._call("create", "--name", name, agent, timeout=CREATE_TIMEOUT)
            if res.returncode != 0:
                raise SandboxError(f"sbx create failed ({res.returncode}): {_text(res.stderr)}")
            self._allow(name, network_allow)
            boot_id = self._probe(name)
            if boot_id is None:
                raise SandboxError(f"cannot read the boot id of new sandbox {name}")
        except BaseException:
            self._destroy_quietly(name)
            raise
        self._emit("sandbox.created", name=name)
        return SandboxHandle(name, boot_id)

    def _allow(self, name: str, resources: Sequence[str]) -> None:
        for resource in resources:
            allow = self._call("policy", "allow", "network", "--sandbox", name, resource)
            if allow.returncode != 0:
                raise SandboxError(f"cannot allow {resource!r} for {name}: {_text(allow.stderr)}")

    def allow_network(self, handle: SandboxHandle, resources: Sequence[str]) -> None:
        """Open a per-sandbox window on a running VM (design D2)."""
        self._allow(handle.name, resources)

    def revoke_network(self, handle: SandboxHandle, resources: Sequence[str]) -> None:
        """Remove per-sandbox allow rules; an absent rule is success. Global rules are untouched.

        A removed rule blocks new connections but not open ones (Spike 1); callers
        must also :meth:`restart`.
        """
        name = handle.name
        for resource in resources:
            res = self._call("policy", "rm", "network", "--force", "--sandbox", name,
                             "--resource", resource)
            if res.returncode != 0 and b"not found" not in res.stderr:
                raise SandboxError(f"cannot revoke {resource!r} for {name} ({res.returncode}): "
                                   f"{_text(res.stderr)}")
        self._emit("sandbox.network_revoked", name=name, resources=list(resources))

    def restart(self, handle: SandboxHandle) -> SandboxHandle:
        """Stop and boot the VM, keeping its disk, and return a handle with the new boot id.

        This is the only expected boot id change; any other is ``sandbox-died``.
        """
        name = handle.name
        res = self._call("stop", name)
        if res.returncode != 0 and not _not_found(res):
            raise SandboxError(f"sbx stop failed for {name} ({res.returncode}): {_text(res.stderr)}")
        boot_id = self._probe(name)  # exec starts a stopped VM
        if boot_id is None:
            raise SandboxError(f"cannot read the boot id of {name} after restart")
        self._emit("sandbox.restarted", name=name)
        return SandboxHandle(name, boot_id)

    def reattach(self, handle: SandboxHandle) -> SandboxHandle:
        """The handle for the VM as it is now. Use it between commands, never to excuse a restart during one.

        Same boot id: the same handle. A new id (the VM idled, stopped and was started by the next ``exec``): a handle
        with the new id. The caller must re-prove what a restart could undo (network rules) before trusting it.
        ``exec`` itself still refuses a handle whose id is out of date. Raises :class:`SandboxError` when the VM is
        gone or its boot id cannot be read.
        """
        name = handle.name
        res = self._call("exec", name, "--", "cat", BOOT_ID_PATH, timeout=PROBE_TIMEOUT)
        if res.timed_out or res.returncode != 0:
            raise SandboxError(f"cannot read the boot id of {name} ({res.returncode}): {_text(res.stderr)}")
        boot_id = _text(res.stdout)
        if not _BOOT_ID_RE.fullmatch(boot_id):
            raise SandboxError(f"unexpected boot id from {name}")
        if boot_id == handle.boot_id:
            return handle
        self._emit("sandbox.reattached", name=name, old_boot_id=handle.boot_id, boot_id=boot_id)
        return SandboxHandle(name, boot_id)

    def reachable(self, handle: SandboxHandle, host: str, *, timeout: float = 5.0) -> bool:
        """Can the VM open an HTTPS connection to ``host`` (HTTP status 2xx or 3xx)?

        A health check against honest failure, not a trust decision (the VM is untrusted).
        Raises if the VM cannot be asked at all, so a caller never reads "closed" from silence.
        """
        if not re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]+)?", host):
            raise ValueError(f"invalid host: {host!r}")
        script = f'curl -sS -m {int(timeout)} -o /dev/null -w "%{{http_code}}" https://{host}/ 2>/dev/null; true'
        res = self._call("exec", handle.name, "--", "sh", "-c", script, timeout=timeout + PROBE_TIMEOUT)
        code = _text(res.stdout)
        if res.timed_out or not re.fullmatch(r"[0-9]{3}", code):
            raise SandboxError(f"cannot probe {host} from {handle.name}")
        return 200 <= int(code) < 400

    def chown_tree(self, handle: SandboxHandle, vm_path: str) -> None:
        """Give the exec user ownership of a copied-in tree; copies keep the host uid (Spike 1)."""
        if not vm_path.startswith("/") or ".." in vm_path.split("/") or "\x00" in vm_path or vm_path == "/":
            raise ValueError(f"unsafe VM path: {vm_path!r}")
        res = self._call("exec", "-u", "root", handle.name, "--", "chown", "-R", "agent:agent", vm_path)
        if res.returncode != 0:
            raise SandboxError(f"chown of {vm_path} in {handle.name} failed ({res.returncode}): "
                               f"{_text(res.stderr)}")

    def _destroy_quietly(self, name: str) -> None:
        try:
            self.destroy(name)
        except SandboxError:
            pass

    def destroy(self, handle: SandboxHandle | str) -> None:
        name = self._name(handle)
        try:
            res = self._call("rm", "--force", name)
        except SandboxError as exc:
            self._emit("sandbox.destroy_failed", name=name, error=str(exc))
            raise
        if res.returncode == 0:
            self._emit("sandbox.destroyed", name=name, already_gone=False)
        elif _not_found(res):
            self._emit("sandbox.destroyed", name=name, already_gone=True)
        else:
            message = f"sbx rm failed for {name} ({res.returncode}): {_text(res.stderr)}"
            self._emit("sandbox.destroy_failed", name=name, error=message)
            raise SandboxError(message)

    def state(self, handle: SandboxHandle | str) -> SandboxState:
        name = self._name(handle)
        res = self._call("inspect", name, "--format", "json")
        if _not_found(res):
            return SandboxState.MISSING
        if res.returncode != 0:
            raise SandboxError(f"sbx inspect failed ({res.returncode}): {_text(res.stderr)}")
        try:
            value = json.loads(res.stdout)["state"]
            return SandboxState(value)
        except (ValueError, KeyError, TypeError) as exc:
            raise SandboxError(f"unexpected sbx inspect output for {name}: {exc}") from exc

    def list_names(self, prefix: str = "") -> list[str]:
        res = self._call("ls", "--json")
        if res.returncode != 0:
            raise SandboxError(f"sbx ls failed ({res.returncode}): {_text(res.stderr)}")
        try:
            rows = json.loads(res.stdout)
            names = [row["name"] for row in rows]
        except (ValueError, KeyError, TypeError) as exc:
            raise SandboxError(f"unexpected sbx ls output: {exc}") from exc
        return sorted(n for n in names if n.startswith(prefix))

    def destroy_prefix(self, prefix: str) -> list[str]:
        removed: list[str] = []
        errors: list[str] = []
        for name in self.list_names(prefix):
            try:
                self.destroy(name)
                removed.append(name)
            except SandboxError as exc:
                errors.append(str(exc))
        if errors:
            raise SandboxError("; ".join(errors))
        return removed

    def policy_log(self, handle: SandboxHandle | str) -> list[PolicyEntry]:
        name = self._name(handle)
        res = self._call("policy", "log", name, "--json")
        if res.returncode != 0:
            raise SandboxError(f"sbx policy log failed ({res.returncode}): {_text(res.stderr)}")
        try:
            data = json.loads(res.stdout)
            entries = [(row, True) for row in data.get("allowed") or []]
            entries += [(row, False) for row in data.get("blocked") or []]
            return [PolicyEntry(host=str(row["host"]), allowed=allowed, rule=str(row.get("rule", "")),
                                reason=str(row.get("reason", "")), count=int(row.get("count", 0)),
                                first_seen=str(row.get("first_seen", "")),
                                last_seen=str(row.get("last_seen", "")))
                    for row, allowed in entries]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise SandboxError(f"unexpected sbx policy log output: {exc}") from exc

    # -- exec ---------------------------------------------------------------------

    def _probe(self, name: str) -> str | None:
        """The VM's kernel boot id, or None if it cannot be read (design D2)."""
        try:
            res = self._call("exec", name, "--", "cat", BOOT_ID_PATH, timeout=PROBE_TIMEOUT)
        except SandboxError:
            return None
        if res.timed_out or res.returncode != 0:
            return None
        value = _text(res.stdout)
        return value if _BOOT_ID_RE.fullmatch(value) else None

    def exec(self, handle: SandboxHandle, command: Sequence[str], *, timeout: float,
             kill_grace: float = 5.0, stdin: bytes | None = None,
             env: dict[str, str] | None = None, workdir: str | None = None) -> ExecResult:
        if timeout <= 0 or kill_grace <= 0:
            raise ValueError("timeout and kill_grace must be positive")
        if not command:
            raise ValueError("command must not be empty")
        name = handle.name

        before = self._probe(name)
        if before != handle.boot_id:
            reason = ("cannot read the boot id before the run" if before is None
                      else "sandbox restarted before the run; command not run")
            return ExecResult(None, RunState.SANDBOX_DIED, 0.0, reason=reason)

        args = ["exec"]
        if stdin is not None:
            args.append("-i")
        for key, value in (env or {}).items():
            args += ["-e", f"{key}={value}"]
        if workdir:
            args += ["-w", workdir]
        args += [name, "--", "timeout", "-k", _num(kill_grace), _num(timeout), *command]

        started = self._clock()
        res = self._call(*args, input=stdin, timeout=timeout + kill_grace + HARD_DEADLINE_SLACK)
        elapsed = self._clock() - started

        if res.timed_out:
            # The in-VM timeout should have fired. Stop the VM so nothing keeps running.
            self._stop_quietly(name)
            return ExecResult(None, RunState.TIMED_OUT, elapsed, res.stdout, res.stderr, res.truncated,
                              reason="host deadline reached; sandbox stopped")

        after = self._probe(name)
        if after != handle.boot_id:
            reason = ("cannot read the boot id after the run" if after is None
                      else "sandbox restarted during the run")
            return ExecResult(None, RunState.SANDBOX_DIED, elapsed, res.stdout, res.stderr,
                              res.truncated, reason=reason)

        if res.returncode in TIMEOUT_EXIT_CODES and elapsed >= timeout:
            return ExecResult(res.returncode, RunState.TIMED_OUT, elapsed, res.stdout, res.stderr,
                              res.truncated, reason=f"exceeded {_num(timeout)}s")
        return ExecResult(res.returncode, RunState.EXITED, elapsed, res.stdout, res.stderr, res.truncated)

    def _stop_quietly(self, name: str) -> None:
        try:
            self._call("stop", name)
        except SandboxError:
            pass

    # -- files --------------------------------------------------------------------

    def copy_in(self, handle: SandboxHandle, host_src: Path, vm_dest: str) -> None:
        src = Path(host_src)
        if not src.is_absolute():
            raise CopyError(f"host path must be absolute: {src}")
        if not src.exists() and not src.is_symlink():
            raise CopyError(f"host path does not exist: {src}")
        if not vm_dest.startswith("/") or "\x00" in vm_dest:
            raise CopyError(f"VM path must be absolute: {vm_dest!r}")
        if src.is_dir() and not src.is_symlink() and self._exists(handle, vm_dest):
            self._merge_dir(handle, src, vm_dest)
            return
        self._cp_in(handle, src, vm_dest)

    def _cp_in(self, handle: SandboxHandle, src: Path, vm_dest: str) -> None:
        res = self._call("cp", str(src), f"{handle.name}:{vm_dest}")
        if res.returncode != 0:
            raise CopyError(f"sbx cp into {handle.name} failed ({res.returncode}): {_text(res.stderr)}",
                            res.returncode)

    def _exists(self, handle: SandboxHandle, vm_path: str) -> bool:
        res = self._call("exec", handle.name, "--", "test", "-e", vm_path)
        if res.returncode not in (0, 1):
            raise CopyError(f"cannot inspect {vm_path} in {handle.name} ({res.returncode}): {_text(res.stderr)}",
                            res.returncode)
        return res.returncode == 0

    _MERGE = 'cp -a --no-preserve=ownership "$1"/. "$2"/ && rm -rf "$1"'

    def _merge_dir(self, handle: SandboxHandle, src: Path, vm_dest: str) -> None:
        """``sbx cp`` of a directory onto an existing one nests it (``/work/<name>``) or does nothing (spike S12, 1.1).

        So the directory goes to a fresh scratch path and is merged in the VM; the caller owns the result with
        :meth:`chown_tree` as after any copy.
        """
        scratch = f"/tmp/harness-merge-{uuid.uuid4().hex[:12]}"
        self._cp_in(handle, src, scratch)
        res = self._call("exec", "-u", "root", handle.name, "--", "sh", "-c", self._MERGE, "sh", scratch, vm_dest)
        if res.returncode != 0:
            raise CopyError(f"merge into {vm_dest} in {handle.name} failed ({res.returncode}): {_text(res.stderr)}",
                            res.returncode)

    def image_identity(self, handle: SandboxHandle) -> str | None:
        """``image_digest`` from ``sbx inspect --format json`` (spike S12, 1.2); None when it is not reported."""
        try:
            res = self._call("inspect", handle.name, "--format", "json")
            if res.returncode != 0:
                return None
            value = json.loads(res.stdout).get("image_digest")
        except (SandboxError, ValueError, AttributeError):
            return None
        return value if isinstance(value, str) and value.strip() else None

    _PRECHECK = ('p=$1; if [ -L "$p" ]; then echo link; elif [ -f "$p" ]; then echo "file $(stat -c %s "$p")"; '
                 'elif [ -e "$p" ]; then echo other; else echo absent; fi')

    def copy_out_file(self, handle: SandboxHandle, vm_dir: str, name: str, *,
                      scratch: Path, max_bytes: int) -> FileResult:
        transfer.validate_file_name(name)
        transfer.validate_vm_dir(vm_dir)
        vm_path = vm_dir.rstrip("/") + "/" + name

        # Advisory only: the VM is untrusted. It tells absent from broken and avoids
        # copying what we would refuse. The real checks run on the host below.
        pre = self._call("exec", handle.name, "--", "sh", "-c", self._PRECHECK, "sh", vm_path)
        if pre.returncode != 0:
            raise CopyError(f"cannot inspect {vm_path} in {handle.name} ({pre.returncode}): {_text(pre.stderr)}",
                            pre.returncode)
        kind = _text(pre.stdout).split()
        if kind[:1] == ["absent"]:
            return FileResult(None, "absent")
        if kind[:1] == ["link"]:
            return FileResult(None, "symlink refused")
        if kind[:1] == ["other"]:
            return FileResult(None, "not a regular file")
        if kind[:1] != ["file"] or len(kind) != 2 or not kind[1].isdigit():
            raise CopyError(f"unexpected answer inspecting {vm_path}: {_text(pre.stdout)!r}")
        if int(kind[1]) > max_bytes:
            return FileResult(None, f"file is {kind[1]} bytes, over the {max_bytes} byte cap")

        directory = transfer.make_private_dir(scratch)
        try:
            res = self._call("cp", f"{handle.name}:{vm_path}", str(directory / name))
            if res.returncode != 0:
                raise CopyError(f"sbx cp from {handle.name} failed ({res.returncode}): {_text(res.stderr)}",
                                res.returncode)
            try:
                return FileResult(transfer.read_verified(directory, name, max_bytes))
            except UnsafeFileError as exc:
                return FileResult(None, str(exc))
        finally:
            transfer.remove_tree(directory)


def _num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))
