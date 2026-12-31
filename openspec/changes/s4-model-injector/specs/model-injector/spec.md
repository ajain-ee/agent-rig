## ADDED Requirements

### Requirement: Loopback listener on a random port
The injector SHALL listen only on `127.0.0.1`, on a port chosen by the operating system, for the lifetime of one run, and SHALL expose the port, the matching per-VM network rule `localhost:<port>`, and the base URL `http://host.docker.internal:<port>`.

#### Scenario: Not reachable from other interfaces
- **WHEN** the injector is running
- **THEN** its socket is bound to `127.0.0.1` and not to `0.0.0.0` or any other address

#### Scenario: Parallel injectors do not collide
- **WHEN** two injectors are started at the same time
- **THEN** they use different ports and different per-run secrets

### Requirement: Per-run secret is the writer's fake token
The injector SHALL generate a per-run secret that starts with `sk-ant-oat01-` and SHALL accept a request only when its `Authorization: Bearer` value equals that secret (constant-time comparison). Any other request, including a missing header, a wrong value, another scheme or an `x-api-key` header, SHALL get `403` with a fixed body and SHALL NOT be forwarded.

#### Scenario: Correct secret is accepted
- **WHEN** a request carries `Authorization: Bearer <run secret>` to an allowed path
- **THEN** it is forwarded upstream

#### Scenario: Missing or wrong secret
- **WHEN** a request has no `Authorization` header, a wrong secret, or only `x-api-key`
- **THEN** the response is `403`, the upstream receives nothing, and the `denied` count increases

#### Scenario: Fixed refusal body
- **WHEN** a request is refused
- **THEN** the body is the same fixed text regardless of why, and does not include any part of the request or the secret

### Requirement: Fixed upstream
The injector SHALL forward only to `api.anthropic.com` over TLS with certificate verification. The request's `Host`, path and request target SHALL NOT choose the upstream, and the public factory SHALL NOT accept an upstream parameter. Redirect responses SHALL NOT be followed.

#### Scenario: Host header ignored
- **WHEN** a request carries `Host: evil.example` or an absolute-form request target
- **THEN** the upstream connection still goes to `api.anthropic.com` with `Host: api.anthropic.com`

#### Scenario: Redirect not followed
- **WHEN** the upstream answers with a 3xx redirect
- **THEN** the client receives an error response and no second connection is made

#### Scenario: No upstream parameter on the factory
- **WHEN** the public `model_injector` factory's signature is inspected
- **THEN** it has no parameter that names or changes the upstream host

### Requirement: Narrow request surface
The injector SHALL forward only `POST` requests to `/v1/messages` and `/v1/messages/count_tokens` (with or without a query string). Every other method or path SHALL get `404` and SHALL count as denied. A request body larger than 32 MiB SHALL get `413`.

#### Scenario: Other endpoint blocked
- **WHEN** the writer requests `GET /v1/organizations` or `POST /api/oauth/profile`
- **THEN** the response is `404` and nothing is sent upstream

#### Scenario: Oversized body
- **WHEN** a request body exceeds 32 MiB
- **THEN** the response is `413` and nothing is sent upstream

### Requirement: Credential substitution and header handling
When forwarding, the injector SHALL remove the client's `Authorization`, `x-api-key`, `Host`, `Content-Length`, `Connection`, `Proxy-*`, `Transfer-Encoding` and `Accept-Encoding` headers, set `Authorization: Bearer <real token>` and `Host: api.anthropic.com`, and pass every other request header through unchanged, including `anthropic-beta` and `anthropic-version`.

#### Scenario: Real token replaces the fake
- **WHEN** an allowed request is forwarded
- **THEN** the upstream sees the real token in `Authorization` and never sees the run secret

#### Scenario: Client x-api-key is dropped
- **WHEN** an allowed request also carries `x-api-key`
- **THEN** that header is not forwarded

#### Scenario: Other headers preserved
- **WHEN** a request carries `anthropic-beta: oauth-2025-04-20,…` and `anthropic-version`
- **THEN** both reach the upstream with the same values

### Requirement: Responses are streamed
The injector SHALL send upstream response bytes to the client as they arrive, without waiting for the whole body, so server-sent-event responses reach `claude` incrementally. Hop-by-hop headers and `Set-Cookie` SHALL be removed from responses.

#### Scenario: Long stream is incremental
- **WHEN** the upstream sends event-stream chunks over several minutes
- **THEN** the client receives each chunk soon after it is sent and the connection stays open until the stream ends

#### Scenario: Client disconnects mid-stream
- **WHEN** the client closes the connection during a stream
- **THEN** the upstream connection is closed and the injector keeps serving other requests

### Requirement: The real token never appears in output
The injector SHALL keep the real token only in memory, with a redacted `repr`, and SHALL NOT include the real token or the run secret in any log line, run event, exception message or response. Upstream response bodies with status 400 or above (read up to 64 KiB) and response header values SHALL have every occurrence of the real token replaced before they reach the client.

#### Scenario: Upstream reflects the token
- **WHEN** an upstream error body or header contains the real token
- **THEN** the client receives it replaced by a fixed marker

#### Scenario: Logs are clean
- **WHEN** a run with failures and denied requests ends
- **THEN** neither `run.jsonl` nor the injector's own diagnostics contain the real token or the run secret

#### Scenario: repr is redacted
- **WHEN** the injector or its token source is printed or formatted
- **THEN** the output does not contain the token

### Requirement: Lifecycle is a context manager owned by the orchestrator
`model_injector(...)` SHALL start the listener on entry and, on exit (normal or exceptional), stop accepting connections, close open ones, and release the port. It SHALL log `injector.started`, `injector.stopped` and `injector.probe` events with the port and counters but no secrets.

#### Scenario: Stopped after the block
- **WHEN** the `with` block exits, even by exception
- **THEN** the port no longer accepts connections and `injector.stopped` is logged

#### Scenario: Orchestrator death
- **WHEN** the orchestrator process is killed
- **THEN** no injector process remains, because it ran inside the orchestrator

### Requirement: Start-up probe
The injector SHALL provide a probe that runs a request from inside the VM to a local health path (`/_harness/health`) with the fake token and raises `InjectorUnreachable` if it does not answer `200` within a timeout. The health path SHALL be answered locally with no upstream call, SHALL require the run secret, and SHALL NOT count as model traffic.

#### Scenario: Reachable
- **WHEN** the per-VM rule is in place and the injector runs
- **THEN** the probe succeeds without contacting Anthropic

#### Scenario: Rule missing
- **WHEN** the VM has no rule for the injector's port
- **THEN** the probe raises `InjectorUnreachable` within its timeout

#### Scenario: Health requires the secret
- **WHEN** the health path is requested without the correct secret
- **THEN** the response is `403`

### Requirement: Activity signal
The injector SHALL expose a thread-safe snapshot with the number of model requests, the number of denied requests, the number of upstream errors (5xx or connection failures), and the seconds since the last model request (or none), using an injectable clock. It SHALL NOT decide that a run is stuck.

#### Scenario: Idle writer
- **WHEN** no model request has arrived for 120 seconds
- **THEN** the snapshot reports about 120 seconds since the last request and zero requests if none ever arrived

#### Scenario: Retry burst
- **WHEN** the upstream answers 401 repeatedly
- **THEN** the snapshot shows the request count rising and no successful response

### Requirement: Writer environment
The injector SHALL provide the exact environment for the writer: `ANTHROPIC_BASE_URL` set to its base URL and `CLAUDE_CODE_OAUTH_TOKEN` set to the run secret, and SHALL NOT include the real token.

#### Scenario: Environment contents
- **WHEN** the writer environment is requested
- **THEN** it has exactly those two keys, and the token value equals the run secret
