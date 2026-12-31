## Why

The writer agent needs a model credential, but it runs in a VM we do not trust: a hostile repo or a prompt-injected agent could read a token placed there. `sbx`'s own secret injection did not work for a subscription token (v0.57.0, three tries), so the harness owns a small host-side **model injector**. The VM holds only a fake token; the real one stays on the host. S4 is the last piece before the writer (S6) can run. It also adds the credential check and model canary that S3 deferred to `harness setup`, because a canary only proves something when it goes through the injector.

## What Changes

- Add a **host-side injector**: an HTTP reverse proxy inside the orchestrator process (a context manager: start before the writer, stop after). It listens on loopback only, on a random port, and requires a per-run secret (the writer's fake token); a missing or wrong secret gets `403`. It forwards only to `api.anthropic.com` (hardcoded; the request's path and `Host` never choose the upstream), does not follow redirects, streams responses without buffering, and never echoes the credential in an error body or header.
- **Subscription token only.** API-key support is out of scope (no key to test, and the pilot uses a subscription). The injector replaces the value of the `Authorization: Bearer` header and passes every other header through, including `anthropic-beta`. Spike 1 showed `claude` already sends `anthropic-beta: oauth-2025-04-20` and only calls `POST /v1/messages`, so the injector adds no headers of its own. The writer's environment carries the fake as `CLAUDE_CODE_OAUTH_TOKEN`.
- Load the real token from the **OS keychain**, then a **protected file** (mode `0600`, outside the repo). A value that is not a subscription token (for example an API key) is refused with a clear message.
- Expose an **activity signal** (requests seen, seconds since the last request) and run a **start-up probe** through the injector. S4 reports facts; S6 decides when a silent writer means `ESCALATE(infra)`, because Claude hangs rather than erroring when the injector is unreachable.
- Allow the VM to reach the injector with one per-VM rule, `localhost:<port>`, through the existing `network_allow` (measured: the VM reaches the host at `host.docker.internal:<port>` under that rule).
- **Writer VMs use the `claude` image.** The `shell` image the adapter creates today has no `claude`, node or npm (Spike 2). `create` gets an agent option (`shell` stays the default for verifier VMs); `sbx create --name N claude` works with no workspace mount.
- Extend `harness setup` with a **credential check** and a **model canary** that calls each pinned model ID through the injector from inside a `claude` VM, so it proves the path the writer will use. MVP models: `claude-sonnet-5-5` and `claude-haiku-4-5`.
- Add a test that **scans a VM for the real token** after a call through the injector. It must ignore the `sbx` proxy placeholders (for example `GH_TOKEN=gho_sbxproxy…`), which are not credentials. Add host-side tests that the injector never leaks the token.
- Not in this change: API-key support, the writer session and loop (S6), the hang timeout policy (S6), the budget meter (S7), the `large` path's Opus model ID (unresolved; `claude-opus-4-5` returned 404), a host-side registry proxy, a separate injector process, a shared per-machine injector.

**Spike results (done, this change is not blocked):**
1. Header shape: with `CLAUDE_CODE_OAUTH_TOKEN` set, `claude` sends `Authorization: Bearer <token>` and the oauth beta header, and calls only `/v1/messages`.
2. The `claude` image (2.1.358) runs `claude -p` with `--setting-sources ""` and a fake token, reaches a host server through `host.docker.internal:<port>` under a single `localhost:<port>` rule, and needs no workspace mount. No `apiKeyHelper` appeared in its user settings.

**Assumptions to confirm** (reasoned in `design.md`):
1. The injector runs in-process, one per run (chosen for lifecycle simplicity and automatic parallel runs).
2. Which Claude Code version the harness pins, given the VM image ships a newer one than the host (2.1.358 vs 2.1.308).
3. The first real call through the injector (the canary) works for a subscription token and long streamed responses; neither was tested here.

## Capabilities

### New Capabilities
- `model-injector`: the loopback proxy, its per-run secret, upstream pinning, header handling, streaming, no-leak guarantees, lifecycle, and the activity signal and start-up probe.
- `model-credential`: loading the real subscription token (keychain, then protected file), refusing values that are not subscription tokens, and building the writer's fake token and environment.

### Modified Capabilities
- `harness-setup`: adds the credential check and the model canary through the injector to the check registry.
- `sandbox-adapter`: `create` accepts an agent (default `shell`; the writer uses `claude`).

## Impact

- New code: `src/harness/injector/` (proxy, credential loader, lifecycle); an agent option in `src/harness/sandbox/sbx.py` and `base.py`; new checks registered in `src/harness/sandbox/setup.py`; pinned model IDs (a constant or a policy key; to decide in `design.md`).
- New `run.jsonl` events for injector start, stop and probe (added to `runstore.EVENTS`); the real token and the per-run secret are never logged.
- S6 consumes the injector's context manager, the fake token and base URL for the writer's environment, and the activity signal. S5 and S7 are unaffected.
- Depends on `sbx` accepting `localhost:<port>` per VM (documented in the S3 contract; confirmed in Spike 2) and on the macOS keychain.
- Open risks: no real-token call or long streamed response has been tested through our proxy; the subscription terms for automated use need org confirmation before a team pilot (PRD §16).
- Docs to update: `docs/stories.md`, PRD §6, §12, §13 (drop the API-key path), and a new contract doc `docs/model-injector-contract.md`.
