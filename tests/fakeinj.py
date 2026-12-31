"""A stand-in for the model injector (S4) for tests of the writer and the loop."""

from __future__ import annotations

from harness.injector import Activity, InjectorUnreachable


class FakeInjector:
    network_rule = "localhost:5555"
    base_url = "http://host.docker.internal:5555"

    def __init__(self, *, fail_probe: bool = False) -> None:
        self.fail_probe = fail_probe
        self.probes: list[str] = []          # boot ids the probe ran against
        self.requests = 0
        self.denied = 0
        self.upstream_errors = 0
        self.age: float | None = None

    def probe(self, adapter, handle, **kw) -> None:
        self.probes.append(handle.boot_id)
        if self.fail_probe:
            raise InjectorUnreachable("the VM cannot reach the model injector on port 5555: fake")

    def writer_env(self) -> dict[str, str]:
        return {"ANTHROPIC_BASE_URL": self.base_url, "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-FAKESECRET"}

    def activity(self) -> Activity:
        return Activity(self.requests, self.denied, self.upstream_errors, self.age)
