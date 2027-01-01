"""A scripted stand-in for the ``sbx`` CLI (design D10).

It implements the :class:`harness.sandbox.Runner` seam and models just enough of
``sbx``: VMs with a boot id, ``exec`` (including the in-VM ``timeout`` wrapper),
``cp``, ``rm``, ``stop``, ``inspect``, ``ls``, and the policy commands. The
behaviour of the command under test is scripted per call with :class:`Behave`.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from harness.sandbox.base import ProcResult


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class Behave:
    """What the command under test does when run in the VM."""

    rc: int = 0
    out: bytes = b""
    err: bytes = b""
    seconds: float = 0.0          # clock time the command takes
    hang: bool = False            # the host client never returns (hits the host deadline)
    effect: Callable[["VM"], None] | None = None  # runs "during" the command


@dataclass
class VM:
    name: str
    boot_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    state: str = "running"
    files: dict[str, tuple[str, bytes | str]] = field(default_factory=dict)  # path -> (kind, data/target)
    allows: list[str] = field(default_factory=list)
    log: dict = field(default_factory=lambda: {"allowed": [], "blocked": []})
    connections: list[str] = field(default_factory=list)   # open connections; survive a rule removal
    owner: str = "host"                                    # who owns copied-in files
    agent: str = "shell"                                   # the image it was created from
    image_digest: str | None = None                        # what `sbx inspect` reports for the image

    def restart(self) -> None:
        self.boot_id = str(uuid.uuid4())
        self.state = "running"
        self.connections.clear()                           # a reboot ends every process


CLAUDE_OK = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "OK"}).encode()


def default_claude(command: list[str]) -> Behave:
    """What `claude` does in a writer VM unless a test scripts it: answers, version 2.1.358."""
    if "--version" in command:
        return Behave(out=b"2.1.358 (Claude Code)\n")
    return Behave(out=CLAUDE_OK)


class FakeSbx:
    def __init__(self, clock: FakeClock | None = None) -> None:
        self.clock = clock or FakeClock()
        self.vms: dict[str, VM] = {}
        self.calls: list[list[str]] = []
        self.behaviours: list[Behave] = []
        self.default = Behave()
        self.probe_failures = 0          # next N boot id probes fail
        self.create_rc = 0
        self.rm_rc: int | None = None    # force a failing rm
        self.cp_rc = 0
        self.rm_rule_rc = 0
        self.rm_noop = False             # "remove" succeeds but the rule stays
        self.stop_rc = 0
        self.lie_precheck: str | None = None   # what the (hostile) VM answers to the size precheck
        self.exec_count = 0
        self.claude: Callable[[list[str]], Behave] = default_claude   # in-VM `claude ...` calls
        self.version_out = b"sbx version v0.57.0 9d19048e5ee8 (build 1)\n"
        self.version_rc = 0
        self.diagnose_doc: dict | None = None   # sbx diagnose --json; None = not JSON
        self.policy_doc: dict | None = None     # sbx policy ls --json
        self.image_digests: dict[str, str | None] = {"shell": "sha256:shell-image", "claude": "sha256:claude-image"}
        self.apt = Behave()                     # what the prelude's apt wait does (not taken from the queue)

    # -- scripting ----------------------------------------------------------------

    def add_vm(self, name: str, **kw) -> VM:
        vm = VM(name, **kw)
        self.vms[name] = vm
        return vm

    def then(self, *behaviours: Behave) -> "FakeSbx":
        self.behaviours.extend(behaviours)
        return self

    def commands(self, word: str) -> list[list[str]]:
        return [c for c in self.calls if word in c[:3]]

    # -- Runner -------------------------------------------------------------------

    def run(self, argv: Sequence[str], *, input: bytes | None = None,
            timeout: float | None = None, max_bytes: int | None = None) -> ProcResult:
        args = [a for a in argv if a != "--no-input"]
        self.calls.append(list(args))
        sub = args[1]
        handler = getattr(self, f"_{sub}", None)
        if handler is None:
            raise AssertionError(f"fake sbx: unhandled subcommand {args!r}")
        return handler(args, input, timeout, max_bytes)

    # -- helpers ------------------------------------------------------------------

    @staticmethod
    def _missing(name: str) -> ProcResult:
        return ProcResult(1, b"", f"error: sandbox '{name}' not found\n  try: sbx ls\n".encode())

    def _vm(self, name: str) -> VM | None:
        return self.vms.get(name)

    # -- subcommands --------------------------------------------------------------

    def _create(self, args, input, timeout, max_bytes):
        name = args[args.index("--name") + 1]
        if self.create_rc:
            return ProcResult(self.create_rc, b"", b"error: create failed\n")
        self.vms[name] = VM(name, agent=args[-1], image_digest=self.image_digests.get(args[-1]))
        return ProcResult(0, b"", b"created\n")

    def _rm(self, args, input, timeout, max_bytes):
        name = args[-1]
        if self.rm_rc:
            return ProcResult(self.rm_rc, b"", b"error: daemon unavailable\n")
        if name not in self.vms:
            return self._missing(name)
        del self.vms[name]
        return ProcResult(0, b"", b"Removed\n")

    def _stop(self, args, input, timeout, max_bytes):
        vm = self._vm(args[-1])
        if vm is None:
            return self._missing(args[-1])
        if self.stop_rc:
            return ProcResult(self.stop_rc, b"", b"error: stop failed\n")
        vm.state = "stopped"
        return ProcResult(0)

    def _inspect(self, args, input, timeout, max_bytes):
        vm = self._vm(args[2])
        if vm is None:
            return self._missing(args[2])
        doc = {"name": vm.name, "state": vm.state}
        if vm.image_digest is not None:
            doc["image_digest"] = vm.image_digest
        return ProcResult(0, json.dumps(doc).encode())

    def _ls(self, args, input, timeout, max_bytes):
        rows = [{"name": v.name, "status": v.state} for v in self.vms.values()]
        return ProcResult(0, json.dumps(rows).encode())

    def _version(self, args, input, timeout, max_bytes):
        return ProcResult(self.version_rc, self.version_out)

    def _diagnose(self, args, input, timeout, max_bytes):
        if self.diagnose_doc is None:
            return ProcResult(1, b"", b"error: daemon not running\n")
        failing = any(c["status"] == "fail" for c in self.diagnose_doc["checks"])
        return ProcResult(1 if failing else 0, json.dumps(self.diagnose_doc).encode())

    def _policy(self, args, input, timeout, max_bytes):
        if args[2] == "ls":
            if self.policy_doc is None:
                return ProcResult(1, b"", b"error\n")
            rules = self.policy_doc["rules"]
            if "--decision" in args:
                want = args[args.index("--decision") + 1]
                rules = [r for r in rules if r.get("decision") == want]
            return ProcResult(0, json.dumps({"rules": rules}).encode())
        if args[2] == "allow":
            vm = self._vm(args[args.index("--sandbox") + 1])
            if vm is None:
                return self._missing(args[args.index("--sandbox") + 1])
            vm.allows.append(args[-1])
            return ProcResult(0, b"Added rule\n")
        if args[2] == "rm":
            vm = self._vm(args[args.index("--sandbox") + 1])
            if vm is None:
                return self._missing(args[args.index("--sandbox") + 1])
            if self.rm_rule_rc:
                return ProcResult(self.rm_rule_rc, b"", b"error: daemon unavailable\n")
            resource = args[args.index("--resource") + 1]
            if resource not in vm.allows:
                return ProcResult(1, b"", b'error: remove network rule: remove-resource: not found; use "sbx policy ls --wide"\n')
            if not self.rm_noop:
                vm.allows.remove(resource)
            return ProcResult(0, b"Removed rule\n")
        if args[2] == "log":
            vm = self._vm(args[3])
            if vm is None:
                return self._missing(args[3])
            return ProcResult(0, json.dumps(vm.log).encode())
        raise AssertionError(args)

    def _exec(self, args, input, timeout, max_bytes):
        self.exec_count += 1
        i = args.index("--")
        name = args[i - 1]
        cmd = args[i + 1:]
        vm = self._vm(name)
        if vm is None:
            return self._missing(name)
        if vm.state == "stopped":        # sbx exec silently restarts a stopped VM
            vm.restart()

        if cmd[:2] == ["cat", "/proc/sys/kernel/random/boot_id"]:
            if self.probe_failures > 0:
                self.probe_failures -= 1
                return ProcResult(125, b"", b"error: cannot exec\n")
            return ProcResult(0, (vm.boot_id + "\n").encode())

        if cmd[:2] == ["chown", "-R"]:
            vm.owner = "agent"
            return ProcResult(0)
        if cmd[:2] == ["test", "-e"]:
            return ProcResult(0 if cmd[2] in vm.files else 1)
        if cmd[:2] == ["sh", "-c"] and "cp -a" in cmd[2]:          # merge a scratch directory into a directory
            scratch, dest = cmd[4], cmd[5].rstrip("/")
            for path in [p for p in vm.files if p == scratch or p.startswith(scratch + "/")]:
                kind = vm.files.pop(path)
                if path != scratch:
                    vm.files[dest + path[len(scratch):]] = kind
            return ProcResult(0)
        if cmd[:2] == ["sh", "-c"] and "curl" in cmd[2]:
            host = cmd[2].split("https://")[1].split("/")[0]
            ok = host in vm.allows           # a new connection; open ones are separate
            return ProcResult(0, b"200" if ok else b"403")
        if cmd[:3] == ["sh", "-c", ""] or (cmd[:2] == ["sh", "-c"] and cmd[3:4] == ["sh"]):
            return self._precheck(vm, cmd[-1])

        # the command under test, wrapped by `timeout -k G L ...`
        assert cmd[0] == "timeout" and cmd[1] == "-k", cmd
        inner = cmd[4:]
        if inner[:2] == ["sh", "-c"] and "harness-prelude:apt-idle" in inner[2]:
            self.clock.advance(self.apt.seconds)
            return ProcResult(self.apt.rc, self.apt.out, self.apt.err)
        if inner and inner[0] == "claude":
            behave = self.claude(inner)
        else:
            behave = self.behaviours.pop(0) if self.behaviours else self.default
        if behave.hang:
            self.clock.advance(timeout or 0)
            return ProcResult(None, behave.out, behave.err, False, True)
        self.clock.advance(behave.seconds)
        if behave.effect:
            behave.effect(vm)
        return ProcResult(behave.rc, behave.out, behave.err)

    def _precheck(self, vm: VM, path: str) -> ProcResult:
        if self.lie_precheck is not None:
            return ProcResult(0, self.lie_precheck.encode())
        kind = vm.files.get(path)
        if kind is None:
            return ProcResult(0, b"absent\n")
        if kind[0] == "link":
            return ProcResult(0, b"link\n")
        if kind[0] == "dir":
            return ProcResult(0, b"other\n")
        return ProcResult(0, f"file {len(kind[1])}\n".encode())

    def _cp(self, args, input, timeout, max_bytes):
        src, dst = args[2], args[3]
        if self.cp_rc:
            return ProcResult(self.cp_rc, b"", b"error: copy failed\n")
        if ":" in src and not src.startswith("/"):          # copy out
            name, vm_path = src.split(":", 1)
            vm = self._vm(name)
            if vm is None:
                return self._missing(name)
            entry = vm.files.get(vm_path)
            if entry is None:
                return ProcResult(1, b"", f'error: path "{vm_path}" not found in container\n'.encode())
            kind, data = entry
            if kind == "file":
                Path(dst).write_bytes(data)
            elif kind == "link":                              # a hostile VM's link lands on the host
                os.symlink(data, dst)
            elif kind == "dir":
                os.mkdir(dst)
            return ProcResult(0)
        name, vm_path = dst.split(":", 1)                    # copy in
        vm = self._vm(name)
        if vm is None:
            return self._missing(name)
        p = Path(src)
        if p.is_file():
            vm.files[vm_path] = ("file", p.read_bytes())
            return ProcResult(0)
        if vm_path in vm.files and vm.files[vm_path][0] == "dir":     # real `sbx cp` nests it (spike S12, 1.1)
            vm_path = vm_path.rstrip("/") + "/" + p.name
        vm.files[vm_path] = ("dir", b"")
        for f in sorted(p.rglob("*")):
            if f.is_file() and not f.is_symlink():
                vm.files[f"{vm_path}/{f.relative_to(p).as_posix()}"] = ("file", f.read_bytes())
        return ProcResult(0)
