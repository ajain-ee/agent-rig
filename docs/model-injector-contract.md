# Model injector contract (from change `s4-model-injector`)

What later stories can rely on. Code: `src/harness/injector/`, `src/harness/models.py`, the `credential` and `model-canary` checks in `src/harness/sandbox/setup.py`. Subscription token only.

## Using it (S6)
```python
with model_injector(runlog=run) as inj:            # real token from keychain, then ~/.harness/credentials/anthropic-oauth
    with sandbox_session(adapter, sandbox_name(run.run_id, "writer"),
                         network_allow=[inj.network_rule],      # "localhost:<port>", the only rule
                         agent="claude") as vm:
        inj.probe(adapter, vm)                      # InjectorUnreachable -> ESCALATE(infra), before the writer starts
        adapter.exec(vm, ["claude", "-p", briefing, "--setting-sources", "", "--model", WRITER_MODEL, ...],
                     timeout=..., env=inj.writer_env(), workdir=...)
        act = inj.activity()                        # Activity(requests, denied, upstream_errors, last_request_age_s)
# the VM is destroyed first, then the injector stops
```

| Name | Meaning |
|---|---|
| `model_injector(token=None, *, runlog=None, clock=..., loader=load_token)` | Context manager. Upstream is fixed to `api.anthropic.com`; there is no parameter to change it. |
| `inj.network_rule` | `localhost:<port>`, to pass as `network_allow` |
| `inj.base_url` | `http://host.docker.internal:<port>` |
| `inj.writer_env()` | Exactly `ANTHROPIC_BASE_URL` and `CLAUDE_CODE_OAUTH_TOKEN` (the per-run secret, never the real token). Pass it as `env=` to `exec`. |
| `inj.probe(adapter, vm, timeout=15)` | From inside the VM, `curl` the injector's local health path. No upstream call, no cost. Raises `InjectorUnreachable` (a `SandboxError`). |
| `inj.activity()` | Thread-safe snapshot, see below |
| `harness.models` | `WRITER_MODEL`, `CHEAP_MODEL`, `PINNED_MODELS`, `TESTED_CLAUDE_VERSION`. Pinned per harness release, never from policy. Explicit IDs, never aliases. |
| `create(name, agent="shell"\|"claude")` | `claude` for writer VMs. Any other value raises before `sbx` runs. |

## What `Activity` means
`Activity(requests, denied, upstream_errors, last_request_age_s)`. **Facts only; S6 decides what they mean.**

| Field | Counts |
|---|---|
| `requests` | Authorised `POST /v1/messages` or `/count_tokens` requests forwarded upstream (the health probe does not count) |
| `denied` | Refused requests: wrong or missing secret (403), other path or method (404), body too large (413), malformed length (400) |
| `upstream_errors` | Upstream 5xx and connection failures, and refused redirects |
| `last_request_age_s` | Seconds since the last forwarded request; `None` if there has been none |

Measured in the S4 spike: a failing credential makes `claude` retry (2 requests in OAuth mode, 7 in API-key mode on a 401), so a rising `requests` with no success is a real signal, as is a rising `denied`. A hung writer shows as a growing `last_request_age_s`.

## What the proxy does
- Listens on `127.0.0.1:<port chosen by the OS>`. Requires `Authorization: Bearer <run secret>` on every request (constant-time compare); anything else gets `403` with a fixed body.
- Forwards only `POST /v1/messages` and `/v1/messages/count_tokens` (plus query string). Everything else is `404`. The request's `Host` and absolute-form targets never choose the upstream.
- Drops the client's `Authorization`, `x-api-key`, `Host`, `Content-Length`, `Connection`, `Transfer-Encoding`, `Accept-Encoding` and hop-by-hop headers; sets `Authorization: Bearer <real token>` and `Host: api.anthropic.com`; passes every other header through (including `anthropic-beta`).
- Streams the response as it arrives (`Connection: close`). Does not follow redirects (returns `502`). Error bodies (status >= 400, up to 64 KiB) and response headers have the real token replaced by `[redacted]`; a compressed or oversized error body is not relayed (`502`).
- Request bodies are capped at 32 MiB (`413`). Chunked request bodies are decoded.
- `GET /_harness/health` (secret required) answers locally with `200`.
- Logs `injector.started`, `injector.stopped` (with the counters) and `injector.probe` to `run.jsonl`; no event, exception or `repr` carries the token or the secret.

## Credential
Order: macOS keychain item (service `harness-anthropic-oauth`, account = your user), then the file `$HARNESS_HOME/credentials/anthropic-oauth` (default `~/.harness/credentials/anthropic-oauth`: regular file, yours, mode `0600`, no symlink). Never the repo, `.env` or the environment. The value must start with `sk-ant-oat` (a subscription token from `claude setup-token`); an API key is refused.

Create and store it with **`harness credential set`**: it runs `claude setup-token` in your terminal (you approve once in the browser), asks you to paste the token with hidden input, validates it, and stores it in the protected file (atomic write, `0700` directory, `0600` file). `--from-stdin` reads one line from standard input instead (scripts); `--skip-login` skips `claude setup-token` if you already have a token; `--replace` replaces a stored one. `harness credential status` shows the source, file permissions, validity and age without revealing the token; `harness credential remove [--keychain]` deletes it. `set` refuses while a keychain item exists, because the keychain wins and the new file would be ignored.

By hand instead: `security add-generic-password -s harness-anthropic-oauth -a "$USER" -w` (it prompts; do not pass the token as an argument).

## `harness setup`
- `credential`: loads the token and reports where it came from, never the value.
- `model-canary` (needs `sbx`, daemon, virtualization, login, deny-all, credential): starts an injector, creates a `claude` VM (`harness-setup-<id>`) with the injector's rule, probes, reads `claude --version`, then calls each pinned model once (`claude -p "reply with OK" --model <id> --max-turns 1 --output-format json --setting-sources ""`) through the injector. Failures are classified: `injector unreachable`, `rejected by Anthropic`, `model not found`, `timeout`, `sandbox died`. A different Claude Code version is a warning, not a failure. The VM is destroyed before the injector stops.

## Measured facts (2026-12-30, `sbx` v0.57.0, macOS)
| Fact | Evidence |
|---|---|
| With `CLAUDE_CODE_OAUTH_TOKEN`, `claude` sends `Authorization: Bearer` and `anthropic-beta: oauth-2025-04-20,...`; it only calls `POST /v1/messages?beta=true` | Spike 1, local echo server, claude 2.1.308 |
| `sbx create --name N claude` works with no workspace path; ships claude 2.1.358, `curl` 8.14.1 and `python3` 3.14; the `shell` image has no `claude`, node or npm | Spike 2 |
| `localhost:<port>` per-VM rule lets `claude` in the VM reach a host server on `127.0.0.1:<port>` through `http://host.docker.internal:<port>`; a port with no rule answers `403` from the `sbx` proxy | Spike 2, task 1.1 |
| `GH_TOKEN=gho_sbxproxy...` in the VM is a placeholder swapped by the `sbx` proxy, not a credential | Spike 2 |
| After a call through the injector, the sentinel real token was not in the VM's processes (sampled while `claude` ran), environment or disk; the sampler saw the run secret in `claude`'s environment, and the scan found a planted token | `tests/test_injector_sbx_integration.py` |
| A 3-minute event stream (a chunk every 5 s) arrived complete through the proxy | `HARNESS_SLOW_TESTS=1` test |

| A real subscription token against the real `api.anthropic.com` through this proxy: both pinned models answered from a `claude` 2.1.358 VM (`harness setup`: `credential` and `model-canary` pass) with only `/v1/messages` and `/count_tokens` allowed | `harness setup`, `test_real_canary_with_a_stored_token` |

## Direct route to Anthropic (S6 check)
The `claude` image allows `api.anthropic.com:443` for the VM by default (`forward-bypass`). A fake token there gets Anthropic's own `401`; `sbx` injects no credential (`SBX_CRED_ANTHROPIC_MODE=none`). So the real token stays out of the VM, but the injector is not a network chokepoint for the model API.

## Not verified yet
- A long real streamed model answer (the canary's replies are short; a 3-minute fake stream passed).
- Whether a full writer session (tools, `--resume`, subagents) needs a path outside the allowlist. The canary proves one call; if another path is needed, add it to `ALLOWED_PATHS` with a test.
- The subscription terms for automated use (PRD §16) need org confirmation before a team pilot.
