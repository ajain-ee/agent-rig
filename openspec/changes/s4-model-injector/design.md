## Context

S3 gave us VMs (`SbxAdapter`) and a check registry in `harness setup`. S5 gave us the verification half. What is missing before the writer (S6) can run is a way to let `claude` inside a VM call the model without the real credential ever being in the VM.

```
 host (trusted)                                          writer VM (untrusted, deny-all)
 ─────────────────────────────────────────────           ──────────────────────────────────────
 keychain / 0600 file ─► real subscription token
                              │
 model_injector(...)          ▼
  ┌─────────────────────────────────────┐    http://host.docker.internal:<port>
  │ 127.0.0.1:<random>                  │◄───────────────────────────────  claude -p
  │ 1. check fake token == run secret   │    Authorization: Bearer <fake>   CLAUDE_CODE_OAUTH_TOKEN=<fake>
  │ 2. path in allowlist, else 403/404  │                                   ANTHROPIC_BASE_URL=…
  │ 3. swap Authorization ► real token  │                                   --setting-sources ""
  │ 4. TLS to api.anthropic.com only    │
  │ 5. stream the response back         │    one policy rule for this VM:  localhost:<port>
  └─────────────────────────────────────┘
        activity: requests, denied, last_request_age ──► S6
```

**Facts measured for this change** (2026-12-30, macOS, `claude` 2.1.308 on the host, `sbx` v0.57.0; scripts were throwaway and are not kept; fake tokens only):

| Fact | Source |
|---|---|
| With `CLAUDE_CODE_OAUTH_TOKEN` set, `claude -p` sends `Authorization: Bearer <token>` and `anthropic-beta: oauth-2025-04-20,…`; with `ANTHROPIC_API_KEY` it sends `x-api-key` and no oauth beta | Spike 1 (local echo server) |
| In both modes the only request was `POST /v1/messages?beta=true`. A 401 produced 2 requests in OAuth mode and 7 in API-key mode (retries) | Spike 1 |
| The `shell` image has no `claude`, node or npm | Spike 2 |
| `sbx create --name N claude` works with no workspace path. It ships `claude` 2.1.358, has no `apiKeyHelper` in its user settings, and sets `HTTPS_PROXY`, `NO_PROXY` and placeholder credentials such as `GH_TOKEN=gho_sbxproxy…` (not real) | Spike 2 |
| Under `sbx policy allow network --sandbox N localhost:<port>`, `claude -p --setting-sources ""` with `ANTHROPIC_BASE_URL=http://host.docker.internal:<port>` and a fake OAuth token reached a server bound to `127.0.0.1:<port>` on the host | Spike 2 |
| The PRD spike (Dec 24, real token) showed the same shape working for `claude -p` and `--resume`, found no real token in the VM, and showed `claude` hanging when the injector was stopped | PRD §13 |

**Measured later (2026-12-30, tasks 5.1 and 8.3):** a real subscription token (created with `claude setup-token`) and the real `api.anthropic.com`, through this proxy, from a `claude` 2.1.358 VM: `harness setup` passed `credential` and `model-canary`, and both `claude-sonnet-5-5` and `claude-haiku-4-5` answered a single-turn call (`claude -p ... --output-format json --setting-sources ""`) with the allowlist of `/v1/messages` and `/count_tokens` unchanged, so no extra path was needed for that call. The same check passes as an opt-in test (`test_real_canary_with_a_stored_token`). No VM was left behind.

**Still not measured:** a long real streamed answer (the proxy streams; a 3-minute fake event stream passed, but the canary's replies are one line), a full writer session (tools, `--resume`, subagents) and parallel runs.

**Status labels:** *Decided* means agreed in the exploration discussion. *Proposed* is my recommendation, not yet confirmed.

## Goals / Non-Goals

**Goals:**
- The real token never enters a VM, a log, a report, an error body or the repo.
- A compromised writer can only spend the token on `POST /v1/messages` at `api.anthropic.com`, and only while the run's secret is valid.
- A dead or unreachable injector is detected before the writer starts, and S6 gets facts to detect a silent writer.
- `harness setup` proves the exact path the writer will use, with the models the harness pins.
- No new third-party dependency.

**Non-Goals:**
- API-key support (decided; no key to test, pilot uses a subscription).
- The hang timeout, the retry loop and the budget meter (S6, S7).
- Defending against a compromised host or another process of the same user.
- TLS between the VM and the injector (see D4).
- The `large` path's Opus model ID (unresolved; deferred with that path).

## Decisions

### D1. In-process injector, one per run (*Decided*)
A `ThreadingHTTPServer` on a daemon thread inside the orchestrator process, wrapped in a context manager:

```
with model_injector(source, runlog=run) as inj:
    handle = adapter.create(name, agent="claude", network_allow=[inj.network_rule])
    inj.probe(adapter, handle)             # fails fast, before the writer starts
    adapter.exec(handle, [...claude...], env=inj.writer_env(), timeout=...)
```

If the orchestrator dies, the injector dies with it, so no orphan process keeps the token. Each run binds port 0 (the OS picks), so parallel runs do not collide and no port race exists.

*Alternatives:* a separate subprocess (isolates a crash but adds orphan cleanup, a second IPC to the token, and a lifecycle S3 already struggled with for VMs); one shared per-machine daemon (a long-lived token holder and a shared secret, which breaks "per-run").

### D2. Standard library only (*Proposed*)
`http.server` for the listener and `http.client` over `ssl` for the upstream. No `httpx` or `aiohttp`. Reason: the project has two dependencies today, the proxy is small, and `http.client` does not follow redirects, which is the behaviour we want. A worker thread per request is fine for one writer plus retries.

*Alternative:* `aiohttp`/`httpx`. Rejected for now: a new dependency and an event loop in an orchestrator that is synchronous elsewhere. Revisit if streaming turns out badly (see Risks).

### D3. The per-run secret is the writer's fake token (*Decided*)
`secrets.token_urlsafe(32)` prefixed with `sk-ant-oat01-` so any client-side shape check passes (the Spike 2 fake `sk-ant-oat01-FAKEVM` worked). The injector compares the incoming `Authorization: Bearer` value with `hmac.compare_digest`. Missing, wrong, or a different scheme (including `x-api-key`) gets `403` with a fixed body that says nothing about why.

### D4. Plain HTTP over the loopback link (*Proposed*)
The VM talks to `http://host.docker.internal:<port>` (the Spike 2 path). Only the fake token crosses that link, and the link is the host's own virtual network. The injector speaks TLS to Anthropic with default certificate verification. Model traffic (prompts, code) is visible in clear on that local link; this is acceptable here because the other end is the same machine, and is noted in the report's security section later.

*Alternative:* TLS with a per-run certificate. Rejected: `claude` would need a CA in the VM, which is what the `sbx` proxy does with `PROXY_CA_CERT_B64`, and the cost is not justified for a loopback link.

### D5. Narrow request surface (*Proposed*)
Only `POST` to `/v1/messages` and `/v1/messages/count_tokens` is forwarded. Everything else gets `404`. Reason: a compromised writer should not be able to use the token against account, profile or organisation endpoints. The upstream host is a constant; the request's `Host`, an absolute-form request target (`GET http://evil/…`) and the path never choose it.

Header handling when forwarding:
- **Drop:** `Authorization`, `x-api-key`, `Host`, `Content-Length` (recomputed), `Connection`, `Proxy-*`, `Transfer-Encoding`, `Accept-Encoding` (so the injector never has to decode and so error-body scrubbing sees plain text).
- **Set:** `Authorization: Bearer <real token>` and `Host: api.anthropic.com`.
- **Pass through:** everything else, including `anthropic-beta` and `anthropic-version`.

The request body is read in full up to a cap (32 MiB), then forwarded. Larger requests get `413`.

*Alternative:* pass the path through unchecked. Rejected: it widens what a stolen run secret can do for no benefit, since the observed traffic is one endpoint. If the canary or a later `claude` version needs another path, the allowlist grows by one line and a test.

### D6. Streaming without buffering (*Proposed*)
Responses are read from upstream in chunks and written to the client as they arrive, with `Connection: close` and no `Content-Length` for event streams (and the upstream `Content-Length` kept for plain JSON). Reason: the writer uses `--output-format stream-json`, so long server-sent-event responses are the normal case. One connection per request is fine on loopback.

Response headers pass through except hop-by-hop ones and `Set-Cookie`. Redirect responses (3xx) are returned as an error to the client, never followed.

### D7. Never echo the token (*Decided*)
- The token lives only in the injector object, `repr` is redacted, and no log line, event or exception message includes it or the run secret.
- Error bodies from upstream (status >= 400) are read fully (cap 64 KiB) and any occurrence of the real token is replaced before returning. Header values are scrubbed the same way.
- Injector failures return fixed bodies (`403`, `404`, `413`, `502`) that carry no request data.

### D8. Credential source: keychain, then protected file (*Decided*)
`load_token()` tries, in order:
1. macOS keychain: `security find-generic-password -s harness-anthropic-oauth -w` (the account is the current user).
2. A file `$HARNESS_HOME/credentials/anthropic-oauth` (default `~/.harness/credentials/…`). It must be a regular file (not a symlink, via `safefs`), owned by the user, with no group or world permission bits; otherwise it is refused with the `chmod 600` hint.

It never reads a repo `.env` or an environment variable, because the real token must not be reachable by anything the repo or the VM environment can set.

The value must start with `sk-ant-oat` (a subscription token from `claude setup-token`). Anything else, including `sk-ant-api…` (an API key), is refused with "only a subscription token is supported". The check is a positive prefix match on purpose: wrong input fails loudly in `harness setup`, not as an odd 401 mid-run.

Storing it: the hint is `security add-generic-password -s harness-anthropic-oauth -a "$USER" -w` (`-w` last, so `security` prompts and the token is not in shell history or `ps`).

### D9. The writer environment comes from the injector (*Proposed*)
`inj.writer_env()` returns exactly:
```
ANTHROPIC_BASE_URL=http://host.docker.internal:<port>
CLAUDE_CODE_OAUTH_TOKEN=<fake>
```
S6 passes it as `env=` to `adapter.exec` (existing parameter, which `sbx exec -e` carries). The fake appears in the host's process list for the exec; it is worthless without a live injector for that run. S6 owns the remaining flags (`--setting-sources ""`, models, `--plugin-dir`).

### D10. Start-up probe is a health call from inside the VM (*Proposed*)
`inj.probe(adapter, handle)` runs `curl` in the VM against `http://host.docker.internal:<port>/_harness/health` with the fake as the bearer token. The injector answers locally (`200`, no upstream call, no cost) only for a correct secret. This proves, before the writer starts, that the injector is up, the per-VM rule works, and the VM can resolve the host. It does not prove the token or upstream; the canary does that, once, in `harness setup`.

A failed probe raises `InjectorUnreachable`, which S6 maps to `ESCALATE(infra)`. The health path does not count as model traffic in the activity numbers (D11).

*Alternative:* a tiny real model call at the start of every run. Rejected: it costs money and time per run for something the cheap probe already shows, and a token problem is a setup problem.

### D11. Activity signal: facts only (*Decided*)
The injector keeps thread-safe counters and exposes a snapshot:

```
Activity(requests, upstream_errors, denied, last_request_age_s | None)
```
`denied` counts 403/404 (a writer retrying with a wrong secret, or probing other paths), `upstream_errors` counts 5xx and connection failures to Anthropic. The clock is injectable for tests. S4 never decides a run is stuck. S6 combines the signal with the `claude` process state and its own limits. Spike 1 showed retries produce request bursts on auth failure, so a rising `denied` or `upstream_errors` with no good response is a real signal.

### D12. Writer VMs use the `claude` image, chosen by an allowlist (*Decided*)
`create(name, *, network_allow=(), agent="shell")`. Allowed values are `"shell"` and `"claude"`; anything else raises. Reason: `sbx create` also accepts kit references (local directories, ZIP files, git or OCI references), so an unchecked string could pull arbitrary code into a VM. `shell` stays the default, so S3 and S5 callers are unchanged. The create log event records the agent.

### D13. Models and the Claude Code version are constants (*Decided*)
A small `harness.models` module holds the pinned IDs (`claude-sonnet-5-5`, `claude-haiku-4-5`) and the tested Claude Code version (`2.1.358`, the VM image). Both are per harness release (PRD §11), not policy, so a repo cannot change them. `harness setup` compares the VM's `claude --version` to the tested version and **warns, not fails**, on a difference, the same pattern as `sbx`.

*Alternative:* put models in `.harness.yaml`. Rejected: the PRD pins them per harness release, and the canary would then depend on a repo.

### D14. Setup checks: `credential` and `model-canary` (*Decided*)
Both register through the existing `@register`.

- `credential` (requires nothing): loads the token (D8) and reports its source and that it looks like a subscription token, never the value or any part beyond the `sk-ant-oat` prefix check. Fails with the store hint when absent, with the `chmod` hint on a loose file, and with "API keys are not supported" on a wrong type.
- `model-canary` (requires `sbx`, `daemon`, `virtualization`, `login`, `deny-all`, `credential`): starts an injector, creates a `claude` VM named `harness-setup-<hex>` with the injector's rule, probes, then for each pinned model runs `claude -p "reply with OK" --model <id> --max-turns 1 --output-format json --setting-sources ""` through the injector, with a timeout, and checks the result is not an error. Always destroys the VM and stops the injector. Reports the VM's `claude --version`.

A canary failure names the model and distinguishes "injector unreachable" (timeout, no request seen), "rejected by Anthropic" (a 4xx seen) and "model not found" (the opus 404 case), using the activity signal and the JSON result. Cost is a few tokens per model.

### D15. No-leak test (*Decided*)
An opt-in real-VM test (`HARNESS_SBX_TESTS=1`, like S3) runs a `claude` VM against a local fake upstream with a **sentinel** real token (`sk-ant-oat01-SENTINEL…`, never a real credential), makes one call, then scans the VM for the sentinel: `env`, `/proc/*/environ`, `/proc/*/cmdline`, and a recursive grep of the filesystem (excluding `/proc`, `/sys`, `/dev`). It expects zero hits and expects the fake token to appear only where the harness put it. It treats `gho_sbxproxy…` and other `sbx` proxy placeholders as non-credentials. Host-side tests cover echoing: an upstream that reflects the `Authorization` header in an error body must reach the client scrubbed.

The upstream is injectable only on the lower-level `ProxyServer` class (so tests can point at a local fake). The public `model_injector()` factory hardcodes `api.anthropic.com`, and a test asserts the factory exposes no upstream parameter.

## Risks / Trade-offs

- **Streaming through a thread-per-request `http.server` is untested at length** → test with a slow, long fake SSE upstream (minutes of dripping chunks, client reads incrementally); the canary exercises one real stream; if it misbehaves, D2's alternative is the fallback.
- **The first real call through our proxy has never been made** (Spike 2 used an echo server; the Dec 24 spike's proxy code was not kept) → the canary is the first test; implement and run it early in the task order, before the rest of the polish.
- **`claude` in a newer image may call another endpoint** → the allowlist returns 404, the canary fails visibly, and the fix is one path plus a test. A silent wide-open path would be worse.
- **Subscription terms for automated use are unconfirmed** (PRD §16) → not a build blocker; flagged in the report and the pilot checklist.
- **A same-user process on the host can read the fake from the process list and use the loopback port** → it gets only the injector's narrow endpoint for the length of the run, and the same process could already read the keychain. Accepted, noted.
- **Model traffic is plain HTTP on the local link (D4)** → accepted; the real token is not on it.
- **The `claude` image version drifts from the host's and from the tested version (D13)** → warning in setup; version recorded in the run log by S6.
- **The 32 MiB request cap or 64 KiB error cap could cut a legitimate request** → generous for observed traffic; both are constants with tests.
- **`curl` may not exist in the `claude` image** → checked (task 1.1): it does exist, so no fallback is needed.

## Migration Plan

Additive. `create` keeps `shell` as the default, so existing callers and S5 tests are unchanged. New `run.jsonl` events are added to `runstore.EVENTS`. Rollback is deleting `src/harness/injector/` and `models.py` and removing the two setup checks and the `agent` parameter.

## Open Questions

1. **Positive token prefix (`sk-ant-oat`)** vs "anything that is not an API key". Positive is safer; it fails if Anthropic changes the format. Proposed: positive, with the message naming the expected shape.
2. **Path allowlist.** Is `/v1/messages` plus `count_tokens` enough for a full writer session (tools, `--resume`, subagents)? The canary proves one call; the first S6 end-to-end run proves the rest.
3. **Plain HTTP on the local link (D4).** Fine for now; revisit if the pilot's security review asks for TLS.
4. ~~Where `inj.probe` gets `curl` or `python3` in the `claude` image.~~ Resolved (task 1.1): the image has `curl` 8.14.1 and `python3` 3.14.11. A request to a port with no rule returns `403` from the `sbx` proxy (not a connection error), so the probe treats anything other than `200` as unreachable.
