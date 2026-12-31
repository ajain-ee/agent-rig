## 1. Pre-checks and constants

- [x] 1.1 Check what the `claude` image has for the probe: `curl` and `python3` in a throwaway `claude` VM (remove the VM afterwards); record the result in `design.md` (open question 4)
- [x] 1.2 Add `src/harness/models.py` with the pinned model IDs (`claude-sonnet-5-5`, `claude-haiku-4-5`) and the tested Claude Code version (`2.1.358`); test that no alias appears
- [x] 1.3 Add `injector.started`, `injector.stopped` and `injector.probe` to `runstore.EVENTS`

## 2. Credential loader (`model-credential`)

- [x] 2.1 Create `src/harness/injector/credential.py`: redacted `Token` type, keychain source (`security find-generic-password`, runner injectable), protected-file source (regular file, owner, no group/world bits, no symlink via `safefs`), keychain-then-file order
- [x] 2.2 Validate the value: strip whitespace, empty is refused, `sk-ant-oat` prefix required, an API key gets the "only a subscription token is supported" message
- [x] 2.3 Build the missing-credential error with both storage options and no token on a command line
- [x] 2.4 Tests: order, environment ignored, loose permissions, symlink, empty, API key, valid token, `repr`/`str` redaction, hint text

## 3. Proxy core (`model-injector`)

- [x] 3.1 Create `src/harness/injector/proxy.py` with a lower-level `ProxyServer(upstream, token, secret)` on `127.0.0.1:0` (the only place an upstream can be injected, for tests); `http.server` threads, `http.client` upstream with TLS verification, no redirect following
- [x] 3.2 Secret check with `hmac.compare_digest`; fixed `403` body for missing, wrong, other scheme and `x-api-key`-only requests; `denied` counter
- [x] 3.3 Path and method allowlist (`POST /v1/messages`, `/v1/messages/count_tokens`), `404` otherwise, `413` over 32 MiB; ignore `Host` and absolute-form targets
- [x] 3.4 Header rewrite: drop the listed headers, set `Authorization: Bearer <real>` and `Host`, pass the rest (including `anthropic-beta`, `anthropic-version`)
- [x] 3.5 Streaming response path: forward chunks as they arrive with `Connection: close`, keep `Content-Length` for plain JSON, strip hop-by-hop headers and `Set-Cookie`, handle client disconnect by closing upstream
- [x] 3.6 Scrub the real token from error bodies (status >= 400, cap 64 KiB) and response headers; fixed bodies for `502` and friends; redacted `repr`
- [x] 3.7 Tests with a local fake upstream: correct and wrong secret, header rewrite (upstream sees real token, never the fake), `x-api-key` dropped, other headers preserved, path allowlist, oversize body, Host/absolute-form ignored, redirect not followed, upstream reflecting the token is scrubbed, client disconnect mid-stream
- [x] 3.8 Streaming test: a fake upstream that drips SSE chunks for several minutes (fake clock or a short scaled version plus one marked-slow real-time run) and a client that proves incremental delivery

## 4. Injector lifecycle, probe and activity

- [x] 4.1 Create `src/harness/injector/__init__.py` with the public `model_injector(source, *, runlog=None, clock=...)` context manager that hardcodes `api.anthropic.com`; test that its signature has no upstream parameter
- [x] 4.2 Expose `port`, `network_rule` (`localhost:<port>`), `base_url` (`http://host.docker.internal:<port>`), and `writer_env()` (exactly `ANTHROPIC_BASE_URL` and `CLAUDE_CODE_OAUTH_TOKEN`)
- [x] 4.3 Health path `/_harness/health` answered locally with the secret required, not counted as model traffic; `probe(adapter, handle)` runs `curl` (or the fallback from 1.1) in the VM and raises `InjectorUnreachable`
- [x] 4.4 Thread-safe activity snapshot (`requests`, `denied`, `upstream_errors`, `last_request_age_s`) with an injectable clock
- [x] 4.5 Start and stop cleanly (also on exception), log the three events with port and counters only
- [x] 4.6 Tests: stop on exception, port released, two injectors in parallel, probe success and failure with a fake adapter, health without secret, activity counters including a retry burst, logs and events contain neither the token nor the secret

## 5. Early real-token check (do this before the polish)

- [x] 5.1 Store a real subscription token (keychain), run the injector against the real upstream from a small throwaway script outside the repo, and make one `claude -p` call from a `claude` VM; record in `design.md` whether it worked, whether any path outside the allowlist was requested, and how long it took
- [x] 5.2 If `claude` requested another path, add it to the allowlist with a test and update the spec; if streaming misbehaved, apply the fallback in design D2 before continuing

## 6. Adapter agent option (`sandbox-adapter`)

- [x] 6.1 Add `agent: str = "shell"` to `SandboxAdapter.create` in `base.py` and `SbxAdapter.create` in `sbx.py`; allowlist `{"shell", "claude"}`, raise before any `sbx` call otherwise
- [x] 6.2 Include the agent in the `sandbox.creating` event; extend `tests/fakesbx.py` for the `claude` agent
- [x] 6.3 Tests: default is `shell`, `claude` uses no workspace path, a kit reference is refused with no `sbx` call, event names the agent; existing adapter and S5 tests still pass

## 7. `harness setup` checks (`harness-setup`)

- [x] 7.1 Register the `credential` check in `src/harness/sandbox/setup.py`: report the source, never the value, with the storage, `chmod` and wrong-type hints
- [x] 7.2 Register the `model-canary` check (requires `sbx`, `daemon`, `virtualization`, `login`, `deny-all`, `credential`): injector, `claude` VM named `harness-setup-<id>`, probe, one `claude -p` per pinned model with the flags from the spec, always clean up
- [x] 7.3 Classify failures (`injector unreachable`, `rejected by Anthropic`, `model not found`, `timeout`) from the activity signal and the JSON result; read `claude --version` and warn on a different version
- [x] 7.4 Tests with fakes: credential pass and each failure, canary pass, each classified failure, cleanup after a failure, skip when a prerequisite fails, output never contains the token

## 8. Real-VM tests (opt-in, `HARNESS_SBX_TESTS=1`)

- [x] 8.1 Probe test: a `claude` VM with the injector's rule passes the probe; a VM without the rule fails it within the timeout
- [x] 8.2 No-leak scan: sentinel real token, local fake upstream, one `claude -p` call, then scan the VM (`env`, `/proc/*/environ`, `/proc/*/cmdline`, recursive grep excluding `/proc`, `/sys`, `/dev`); expect zero hits and ignore `sbx` proxy placeholders such as `gho_sbxproxy…`
- [x] 8.3 Run the full real canary once with a real token (`harness setup`) and record the outcome, including the VM's `claude --version`; make sure the real-VM tests leave no `harness-*` VM behind

## 9. Docs and wrap-up

- [x] 9.1 Write `docs/model-injector-contract.md` (interfaces for S6: `model_injector`, `writer_env`, `probe`, activity snapshot, `InjectorUnreachable`; the setup checks; the measured facts)
- [x] 9.2 Update `docs/stories.md` (S4 as built, subscription token only) and PRD §6, §12 and §13 (drop the API-key path and the untested `sbx secret set anthropic` plan; record the header, image and probe findings); update the S3 contract's "S4 registers…" note
- [x] 9.3 Run the full test suite and the S5 tests to confirm nothing regressed; check `git status` shows no real token or credential file in the repo
