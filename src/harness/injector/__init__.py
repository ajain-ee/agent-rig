"""Host-side model injector: the real model token stays here, never in a VM (design D1).

    with model_injector(runlog=run) as inj:
        handle = adapter.create(name, agent="claude", network_allow=[inj.network_rule])
        inj.probe(adapter, handle)                      # fails fast, before the writer starts
        adapter.exec(handle, [...claude...], env=inj.writer_env(), timeout=...)

``model_injector`` hardcodes the upstream. The lower-level :func:`serve` takes a
``ProxyServer`` so tests can point at a fake upstream; production code must not use it.
"""

from __future__ import annotations

import secrets
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Protocol

from ..sandbox.base import SandboxAdapter, SandboxError, SandboxHandle
from ..verdict.types import RunState
from .credential import Token, load_token
from .proxy import HEALTH_PATH, Activity, ProxyServer, anthropic_upstream

__all__ = ["Activity", "InjectorUnreachable", "ModelInjector", "model_injector", "serve"]

HOST_FROM_VM = "host.docker.internal"
SECRET_PREFIX = "sk-ant-oat01-"
PROBE_TIMEOUT = 15.0


class InjectorUnreachable(SandboxError):
    """The VM cannot reach the injector, or it did not answer. Callers map this to ``ESCALATE(infra)``."""


class _RunLog(Protocol):
    def log(self, event: str, **fields: Any) -> None: ...


class ModelInjector:
    """A running injector for one run. Holds the per-run secret; never the real token."""

    def __init__(self, proxy: ProxyServer, secret: str, runlog: _RunLog | None = None):
        self._proxy = proxy
        self._secret = secret
        self._runlog = runlog

    def __repr__(self) -> str:
        return f"ModelInjector(port={self.port}, secret=<redacted>)"

    @property
    def port(self) -> int:
        return self._proxy.port

    @property
    def network_rule(self) -> str:
        """The one per-VM policy rule the writer needs."""
        return f"localhost:{self.port}"

    @property
    def base_url(self) -> str:
        return f"http://{HOST_FROM_VM}:{self.port}"

    def writer_env(self) -> dict[str, str]:
        """Exactly the environment the writer needs. The value is the fake token, never the real one."""
        return {"ANTHROPIC_BASE_URL": self.base_url, "CLAUDE_CODE_OAUTH_TOKEN": self._secret}

    def activity(self) -> Activity:
        return self._proxy.activity()

    def probe(self, adapter: SandboxAdapter, handle: SandboxHandle, *, timeout: float = PROBE_TIMEOUT) -> None:
        """From inside the VM, call the injector's local health path. No upstream call, no cost.

        Raises :class:`InjectorUnreachable` unless it answers ``200`` within ``timeout``.
        """
        command = ["curl", "-sS", "-m", str(int(timeout)), "-o", "/dev/null", "-w", "%{http_code}",
                   "-H", f"Authorization: Bearer {self._secret}", f"{self.base_url}{HEALTH_PATH}"]
        detail = ""
        try:
            res = adapter.exec(handle, command, timeout=timeout + 5)
        except SandboxError as exc:
            detail = f"cannot run the probe: {exc}"
        else:
            code = res.stdout_text.strip()
            if res.run_state is RunState.EXITED and res.exit_code == 0 and code == "200":
                self._log("injector.probe", ok=True, port=self.port)
                return
            detail = (f"health check answered {code or 'nothing'} "
                      f"(state {res.run_state.value}, exit {res.exit_code})")
        self._log("injector.probe", ok=False, port=self.port, detail=detail)
        raise InjectorUnreachable(
            f"the VM cannot reach the model injector on port {self.port}: {detail}")

    def _log(self, event: str, **fields: Any) -> None:
        if self._runlog is not None:
            self._runlog.log(event, **fields)


def new_secret() -> str:
    """A per-run secret shaped like a subscription token so a client's shape check passes."""
    return SECRET_PREFIX + secrets.token_urlsafe(32)


@contextmanager
def serve(proxy: ProxyServer, secret: str, runlog: _RunLog | None = None) -> Iterator[ModelInjector]:
    """Start ``proxy`` for the duration of the block and stop it on every exit (design D1)."""
    proxy.start()
    injector = ModelInjector(proxy, secret, runlog)
    injector._log("injector.started", port=proxy.port)
    try:
        yield injector
    finally:
        act = proxy.activity()
        port = proxy.port
        proxy.stop()
        injector._log("injector.stopped", port=port, requests=act.requests, denied=act.denied,
                      upstream_errors=act.upstream_errors)


@contextmanager
def model_injector(token: Token | None = None, *, runlog: _RunLog | None = None,
                   clock: Callable[[], float] = time.monotonic,
                   loader: Callable[[], tuple[Token, str]] = load_token) -> Iterator[ModelInjector]:
    """The production injector: fixed upstream ``api.anthropic.com``, real token from ``token`` or ``loader``."""
    if token is None:
        token, _source = loader()
    secret = new_secret()
    proxy = ProxyServer(anthropic_upstream(), token, secret, clock=clock)
    with serve(proxy, secret, runlog) as injector:
        yield injector
