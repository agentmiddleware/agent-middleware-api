# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased] — planned v1.3.0

### Added — Langfuse tracing and receipt links (default off)

- Governed invokes can emit a background, fail-open Langfuse trace when
  `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `LANGFUSE_HOST` are all
  set. Traces contain linkage and outcome metadata, including a hash of the
  idempotency key, but not raw keys or request/response bodies (#874).
- Migration `051_receipt_langfuse_trace_id` adds a nullable trace link to
  receipts and `ReceiptResponse`. The link is outside the signed payload and
  is not itself signed; existing signatures remain valid. Apply the migration
  with the matching image even when tracing is off. See
  [`docs/schema-051-rollout.md`](docs/schema-051-rollout.md) (#874).

### Added — operator insights and demo-key reporting (default off)

- Bounded, authenticated usage and failure reports provide JSON/CSV views
  over operation evidence, with incomplete capture and uncertain outcomes
  kept explicit. `OPERATION_INSIGHTS_REPORTING_ENABLED` and
  `OPERATION_INSIGHTS_EVENTS_ENABLED` both default to false (#780).
- Demo-key requests can record UTM and referrer attribution; bootstrap admins
  can use `GET /v1/admin/demo-keys/funnel` to compare issued keys with keys
  used at least once by source. Migrations 049 and 050 add the attribution
  and first-use data (#831, #832).

### Security and reliability — merged audit fixes

- Wallet policies enforce their risk-tier ceiling and fail closed when a
  daily spend limit applies but past spend is unknown. x402 payments enforce
  the permit's recipient binding before reserving budget (#612, #615).
- Permit revocation and budget release enforce caller identity in the service;
  permit and receipt reads hide foreign IDs behind the same 404 as missing
  IDs. Foreign-permit denials no longer attach receipts to another tenant's
  permit, and access to older mismatched receipts is restricted (#638, #634,
  #794).
- The local unauthenticated admin fallback now requires explicit
  `ALLOW_UNAUTHENTICATED_DEV_ADMIN=true` as well as its existing local/debug
  conditions; production-like environments refuse the flag. Dev-key
  self-provisioning also rejects DNS-rebinding origins (#620, #794).
- Optional `API_KEY_PEPPER` protects newly stored API-key hashes with
  HMAC-SHA256 while retaining legacy hash verification. Changing or removing
  the pepper invalidates keys issued under the old value (#630).
- Secret settings are masked, and SQL statement logging now requires
  `SQL_ECHO=true` rather than `DEBUG` alone. Enterprise-login usage caps
  use shared atomic counters when Redis is configured and fail closed on a
  Redis outage; without Redis they remain process-local (#629, #637).
- Evidence checks compare zero-charge receipts with their ledger amount.
  Concurrent duplicate refunds return the winning refund, and corrupt
  stored money metadata is rejected rather than silently used (#625, #774).
- Billing charge and transfer idempotency records complete after the debit
  commits, before the success audit write, so an audit failure does not strand
  the key. A retryable ledger-contention refusal also releases the signed quote
  when nothing was charged or dispatched (#795).
- `REQUIRE_IDEMPOTENCY_KEY` can require keys on charge, transfer, and top-up;
  it defaults to false for compatibility. Supplied keys are deduplicated and
  top-up keys are forwarded to Stripe (#627).

### Changed — SDKs, deployment, and public site

- The Python SDK sends an idempotency key on `charge()` and reuses it for
  that call's transport retries; callers should supply a stable key across
  separate calls. Its top-up and legacy MCP helpers also send keys. The
  governed framework helper derives a stable key from permit, tool, arguments
  and optional action ID. LangChain and CrewAI wrapper packaging is prepared
  for release; no publication is implied (#616, #768, #822).
- Docker and CI install locked runtime dependencies; development tools are
  separated from runtime requirements and the production image no longer
  carries the compiler used to build dependencies (#806, #807, #810).
- The public site adds a one-button test-key page, documentation guides and
  reference pages, and a filterable comparison matrix. The test-key page can
  optionally collect an email after issuance without sending the API key
  (#844, #845, #847, #848, #875).

### Fixed — a well-formed MCP result is never `delivery_uncertain`

- The MCP SDK's `ClientSession.call_tool` validates a result against the
  upstream's **live** `outputSchema` after the request is answered, and sends a
  second `tools/list` to fetch it. Because that runs past the dispatch
  boundary, a schema that had drifted from the result, a failing post-call
  `tools/list`, or a schema demanding structured content the result lacked
  raised an exception that discarded the received result. The adapter then
  signed `delivery_uncertain` for a call that had completed: the debit stayed,
  the call was never redispatched, the receipt misstated the outcome, and a
  hostile or drifting upstream could force it (and, with the circuit breaker
  enabled, count it toward opening the breaker).
- The adapter now seeds the SDK's per-session schema cache before the dispatch
  checkpoint (`_bypass_sdk_result_validation`), so the SDK sends no
  post-dispatch `tools/list` and runs no schema validation. A received result
  is judged only by the adapter's own shape, size, and secret checks. This also
  removes a post-dispatch network round trip from every call, and the
  `$ref`-resolution surface (GHSA-rwrf) from the call path on any SDK version.
- **Behavior change:** a well-formed result whose `structuredContent` does not
  match the upstream's advertised output schema is now relayed and charged as a
  `success` instead of ending in a `504 / -32005` receipt. The gateway still
  does not validate results against any output schema; drift detection against
  the startup-pinned schema is not built.
- Unchanged: a call that yields no result (connection lost, timeout, JSON-RPC
  error answering `tools/call`) is still `delivery_uncertain`; a tool-level
  `isError` result is still a refunded `returned_error`; oversized or
  bearer-echoing results are still `response_rejected`. No new outcome, no
  schema or API change.
- The bypass uses a private SDK attribute. If an `mcp` release drops it, the
  call fails closed before the dispatch claim (generic pre-dispatch failure,
  logged as `upstream_mcp_sdk_result_validation_not_disabled`) instead of
  silently reverting to the misclassification.
- The strict expected-failure test
  `test_live_output_schema_drift_must_not_turn_a_completed_call_uncertain` is
  now a plain passing test, with negative-path coverage (drifted schema,
  failing post-call `tools/list`, no structured content, hostile external
  `$ref`, unchanged normal success, the production `_session` over HTTP) and a
  receipt-level test through the governed router. See
  [`docs/mcp-security-posture.md`](docs/mcp-security-posture.md) §3.2 and
  [`docs/failure-semantics.md`](docs/failure-semantics.md).

### Fixed — an upstream response the SDK cannot parse is `response_rejected`

- A `tools/call` response the upstream sent but whose envelope the MCP SDK
  cannot parse (for example `content` that is a string, or a non-boolean
  `isError`) ended as `delivery_uncertain` (504 / `-32005`) through a real SDK
  session, although `_call_tool_once` intended `response_rejected`. The SDK's
  anyio task group rewraps anything raised inside the session block in an
  `ExceptionGroup`, so the adapter's `ValidationError` branch never matched and
  the generic handler classified the call by `dispatch_started` alone. Tests
  that fake the session do not enter the task group, which is why they passed.
- `_call_tool_once` now records the rejection where the error is raised (the
  `call_tool` await), before the session unwinds, and only for a
  `ValidationError` of the `CallToolResult` model, which the SDK raises only
  after the upstream's JSON-RPC result has arrived. The call ends as
  `response_rejected` with code `upstream_response_invalid` (502 / `-32006`):
  the debit stays, the call is never redispatched, and a replay returns the same
  receipt. A validation error for any other model, such as the request the SDK
  builds before sending (a non-string key in `arguments`: the claim is
  committed and nothing reaches the upstream), says nothing about a response
  and is classified as before, as `delivery_uncertain`.
- Outcome precedence is unchanged where a handler already applied it: claim
  contention, then a transport guard rejection, then a known received result,
  then this rejection, then `delivery_uncertain` only when no response was
  obtained. The outer `ValidationError` / `JSONDecodeError` branch did not apply
  the "a result is already in hand" rule, so such an error raised only while the
  session closes could turn a received result into `response_rejected`, or
  replace a known rejection's code. It now applies it, and applies the same
  parse-failure rule as the `call_tool` await (`_is_unparseable_response`): after
  dispatch, a `CallToolResult` validation error or a JSON decode error is
  `response_rejected`, and any other validation error is `delivery_uncertain`.
  That branch is reached only by a session that does not wrap exceptions, where
  the request-build error above would otherwise have been labeled a rejection
  again.
- **Behavior change, `POST /mcp` (where enabled):** `response_rejected` is
  charged like `delivery_uncertain`, so it is now returned like it: a
  `tools/call` result with `isError: true`, text saying the upstream answered but
  the answer was unusable and the effect is unknown, the do-not-resend
  instruction, the receipt, and `_meta["io.agentmiddleware/outcome"]` with
  `status: "unknown"` and `reason: "response_rejected"`. It was a bare `-32006`,
  the code that refunded, retry-safe failures (`upstream_returned_error`,
  `upstream_pre_dispatch_failed`) also use, so a model shown only the message
  could resend a call whose charge stands and whose tool probably ran. This
  applies to any `response_rejected` outcome, because `mcp_standard.py` matches
  on the reason, not the cause: for example an unparseable envelope, an
  oversized result, a result echoing the bearer token, a non-identity
  `Content-Encoding` or malformed `Content-Length` after dispatch, a result that
  cannot be canonicalized, and a result the persistence layer rejects. Those
  refunded failures stay JSON-RPC errors. `/mcp/messages` and REST are
  unchanged. The helper is now `_unknown_outcome_tool_result` (was
  `_delivery_uncertain_tool_result`).
- **Behavior change:** a malformed envelope is no longer counted toward the
  optional circuit breaker. The `response_rejected` path never fed it (an
  oversized or bearer-echoing result did not either); `delivery_uncertain` does.
- Documented, not changed: with the optional reconcile worker enabled,
  `response_rejected` is terminal and is never probed or refunded; only
  `delivery_uncertain` is leased for a provider status probe.
- Unchanged: a call with no response (connection dropped, timeout, JSON-RPC
  error answering `tools/call`) is still `delivery_uncertain`; a malformed
  `initialize` answer is still a pre-dispatch failure. **Not covered:** a body
  that is not a JSON-RPC message at all (non-JSON text, `"jsonrpc": "1.0"`,
  neither `result` nor `error`, or an unknown request id). The SDK transport
  logs the parse error and forwards it into the session, whose default message
  handler discards it, so the request is never answered and the call ends as
  `delivery_uncertain` after the call timeout. The SDK's log line quotes the
  start of the body; that is unchanged.
- New tests drive a real SDK session behind the real adapter, in memory and over
  the production Streamable HTTP client: four envelope shapes, a fixture guard
  (the envelope must reach the client and fail there), the no-response
  boundary, a request that cannot be built stays `delivery_uncertain` (also with
  a session that does not wrap exceptions), a malformed `initialize` stays
  pre-dispatch, a secret-echo check, the gateway outcome recorded on `/mcp`
  (`failed` for a rejected response, `unknown` for an undelivered one), and
  governed-router tests on `/mcp/messages` (one debit, one dispatch, a
  `response_rejected` receipt, no redispatch on replay, circuit breaker closed,
  against a JSON-RPC error that opens it) and on `/mcp`. See
  [`docs/mcp-security-posture.md`](docs/mcp-security-posture.md) §3.2 and
  [`docs/failure-semantics.md`](docs/failure-semantics.md).

### Changed — documentation re-pinned to the current code

- **Supported endpoint decided.** `POST /mcp/messages` and the REST invoke route
  are the live governed path in the supported pilot. `POST /mcp` ships off
  (`ENABLE_STANDARD_MCP_ENDPOINT` defaults to false) and the production runbook
  keeps it off, because it mints a permit and generates an idempotency key on the
  caller's behalf. `README.md` and `SECURITY_LIMITATIONS.md` no longer call it the
  supported or preferred path today; `docs/mcp-security-posture.md` records the
  decision instead of describing a contradiction; `docs/gateway-overhead.md` no
  longer calls `/mcp/messages` "not the supported endpoint".
- `file:line` citations in `docs/mcp-security-posture.md` and
  `docs/gateway-overhead.md` were written against a base more than a thousand
  commits older. Of 17, 15 had moved (by 1 to about 970 lines), one SDK range
  was a line short, and one (`mcp.py:15`) was still right. Each is re-pinned and
  the claim beside it re-read. Claims that no longer held, corrected: the `idempotency_key_required`
  refusal applies to a call that names a permit and sends no key (a governed
  call that names no permit is refused sooner, as `permit_required`,
  `action_permit_required` or `Tool not found`, and an action-bound call gets a
  server-derived `act1-` key and is never refused for lack of one); a signed
  `denied` receipt is issued only when
  the permit names the caller's wallet; the SDK validation range is
  `mcp/client/session.py:412-448`; `docs/exit-and-export.md` said no
  OpenTelemetry instrumentation exists, but optional tracing
  (`OTEL_TRACING_ENABLED`, default off) does; and the poisoning-test docstring
  named one call site of `register_configured_upstream_mcp` where
  `scripts/failure_lab.py` is a second.
- `docs/gateway-overhead.md` is re-measured twice on this base, with the load
  average recorded: first call p50 29.5–30.9 ms and replay p50 5.4–5.6 ms
  (earlier runs: 29.5–31.9 ms and 4.4–4.7 ms), results in
  `docs/research/gateway-overhead-2026-10-23/`. The public site's figure is not
  touched.
- `TROUBLESHOOTING.md` gains a `response_rejected` receipt section.
- Further claims corrected after a second review. The posture page said
  operator permit constraints apply only on `/mcp/messages` and REST; `POST /mcp`
  honours a permit the caller names (`_meta["io.agentmiddleware/permit_id"]` or
  `mcpContext.permit_id`), enforcing `forbidden_fields` with a signed `denied`
  receipt, refuses action-bound tools without one, and mints an unconstrained
  permit only when the reference is omitted (now pinned by a test). It said there
  is no KMS and no row-level security; an AWS KMS signing backend
  (`TRUST_SIGNING_BACKEND=aws_kms`) and PostgreSQL row-level security
  (`TENANT_RLS_MODE=enforce`) exist as opt-ins, default off. The posture page now
  notes that the refunded `upstream_returned_error` relays the upstream's result
  payload (`error.data.upstream_result` on `/mcp/messages` and `/mcp`,
  `detail.upstream_result` in the HTTP 502 body on REST), and that a keyless
  `/mcp` call's generated key is readable in the signed receipt as the forwarded
  key. `docs/exit-and-export.md` no longer says traces are not produced.
  `docs/gateway-overhead.md` quotes only the first-call p99 and max, and
  records the kernel release rather than a macOS version the result files do not
  contain. A comment in `mcp_standard.py` that said a keyless call's key is
  "never returned" is corrected.
- Endpoint wording, leftovers. The REST invoke route's OpenAPI description no
  longer tells every integration to call `POST /mcp`; it points at
  `/.well-known/agent.json` as the `/mcp/messages` description does, and
  `docs/openapi.json` is regenerated. The Cursor plugin README and skill say the
  standard endpoint ships off and the plugin works only against a deployment that
  enables it. `README.md` names the REST invoke route as supported;
  `docs/authority-required-flow.md` and two test docstrings no longer present
  `/mcp` as the surface integrations are told to use. The plugin's
  `mcp.json`, which targets `/mcp` on the first-party host, is deliberately left
  as is: that is a product decision.

### Added — per-upstream concurrency limit and circuit breaker (default off)

- `UPSTREAM_MAX_CONCURRENCY_PER_UPSTREAM` (default `0`, unlimited) caps
  in-flight calls to one upstream MCP server with a process-local
  `asyncio.Semaphore` keyed by the upstream base URL. It is not shared
  across processes.
- `UPSTREAM_CIRCUIT_BREAKER_ENABLED` (default `false`) with
  `UPSTREAM_CIRCUIT_BREAKER_FAILURE_THRESHOLD` (default `5`) and
  `UPSTREAM_CIRCUIT_BREAKER_RECOVERY_SECONDS` (default `30`) opens that
  process's breaker after transport failures or timeouts before the
  dispatch checkpoint, and after `delivery_uncertain` outcomes. Counting
  `delivery_uncertain` does not change that call: the debit stands, the
  receipt stays, and the gateway does not redispatch.
- When either control refuses, it does so before permit reservation,
  debit, or dispatch claim. The response is a retryable JSON-RPC error
  (`-32005`) with `retry_after_seconds`, nothing is charged, no receipt
  is minted, and the idempotency key is released. With both controls at
  their defaults the dispatch path is unchanged. See
  [`docs/upstream-concurrency-and-breaker.md`](docs/upstream-concurrency-and-breaker.md).

### Added — stuck-work sweep (SEL-330)

- `periodic_cleanup` runs `run_stuck_work_sweep` whether or not
  `UPSTREAM_RECONCILE_WORKER_ENABLED` is on. It logs one
  `stuck_work_alert` warning with age buckets and the oldest age for
  unresolved `delivery_uncertain` rows past
  `STUCK_WORK_UNCERTAIN_ALERT_AGE_SECONDS` (default 3600), the same age
  threshold for idempotency records that still need review, and a count of
  reconcile leases past `STUCK_WORK_LEASE_GRACE_SECONDS` (default 300).
- Expired leases are alert-only. Claim already treats
  `reconcile_lease_expires_at IS NULL OR <= now` as free, so the sweep does
  not null `reconcile_lease_owner` or `reconcile_lease_expires_at`.
  `STUCK_WORK_LEASE_REAPER_ENABLED` (default true) gates that alert.
- The sweep does not change attempt state, ledger rows, wallet balance, or
  permit budget, and it does not redispatch. Master switch
  `STUCK_WORK_SWEEP_ENABLED` defaults to true. See
  [`docs/stuck-work-sweep.md`](docs/stuck-work-sweep.md).

### Added — optional OpenTelemetry tracing (default off)

- `OTEL_TRACING_ENABLED` defaults to false. When it is false, or when the
  `otel` extra is not installed, the governed path does not configure a
  tracer and does not add HTTP middleware. Install with the `otel` extra
  (`opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp`);
  those packages are not in `requirements.txt`.
- When enabled, spans are `http.request`, `mcp.invoke`, `mcp.reserve`,
  `mcp.dispatch_claim`, `mcp.upstream_dispatch`, and `mcp.receipt`.
  `mcp.upstream_dispatch` adds a W3C `traceparent` header on the upstream
  request when the HTTP client accepts header assignment.
- Span attributes are limited to tool name, outcome state, wallet id hash,
  and attempt id. Secrets, API keys, request bodies, and arguments are not
  attributes. `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_SERVICE_NAME` are
  honored. See [`docs/opentelemetry-tracing.md`](docs/opentelemetry-tracing.md).
- A tracer, provider, or span-processor exception during span start, enter,
  exit, attribute write, end, or `traceparent` injection is logged once at
  debug and ignored. A broken OpenTelemetry install (including non-`ImportError`
  failures while importing) leaves tracing off with a warning instead of
  aborting startup or skipping a governed body. The governed call still runs
  once, and an exception
  raised by that call propagates unchanged. Tracing cannot mark a call that
  was not sent as `delivery_uncertain`.

### Changed — `mcpContext` and `mcp_context` accepted on every MCP route

- The call context is `mcpContext` (canonical) on JSON-RPC `tools/call`
  (`/mcp/messages`, `/mcp`) and on the deprecated REST invoke
  `/mcp/tools/{service_id}/invoke`; `mcp_context` is accepted as an alias on
  all of them. Previously each route refused the other route's spelling.
- Sending both spellings is accepted only when they are identical; differing
  values are refused before any effect (JSON-RPC `-32602`, REST `422`). The
  replay identity does not depend on the spelling.
- The REST OpenAPI schema (`ToolCallRequest`) now names the field
  `mcpContext`, and its idempotency-key source label is
  `mcpContext.idempotency_key`. Docs and examples show `mcpContext`.

### Added — staging pilot for the `delivery_uncertain` reconcile worker (defaults unchanged)

- The refund-partner fixture (`tests/support/mcp_refund_partner_app.py`,
  excluded from the production image) now answers `POST /status` for the
  reconciler's status probe. An effect row is `executed`, including while
  `after_effect=hang` is still holding the response. An invocation that has
  not finished deciding answers `pending` (treated as unknown).
  `not_executed` is returned only when the fixture database still holds the
  decision row written before any effect and that decision completed with no
  effect row. An empty or erased database answers `unknown`. The staging
  pilot requires a Railway volume for `MCP_REFUND_PARTNER_DB_PATH`.
  Production defaults stay `UPSTREAM_RECONCILE_WORKER_ENABLED=false` and
  `UPSTREAM_RECONCILE_REFUND_ON_ATTESTED_NOT_EXECUTED=false`. Staging steps:
  [`docs/reconcile-staging-pilot.md`](docs/reconcile-staging-pilot.md).

### Added — leased `delivery_uncertain` reconciler with upstream status probe (default off)

- `UpstreamMcpStatusProbe` asks an operator-configured, same-origin
  `MCP_UPSTREAM_STATUS_URL` what happened to a forwarded invocation, using the
  configured upstream bearer. Only an HTTP 200 answer that echoes the
  forwarded identifiers is evidence. A 404 is always "unknown".
- The reconciler leases rows (`FOR UPDATE SKIP LOCKED`, lease expiry), probes
  outside any transaction, and resolves each row with a conditional update.
  Backoff and resolution are now durable. A "not executed" answer is acted on
  only after dispatch time + upstream timeout + clock-skew allowance. It
  refunds and releases budget only under the separate
  `UPSTREAM_RECONCILE_REFUND_ON_ATTESTED_NOT_EXECUTED` policy, through the
  existing once-only refund and release gates. Receipts are never rewritten.
  Tools without a status endpoint stay in manual review. Still at-most-once
  dispatch, not exactly-once execution. Migration
  `047_dispatch_reconcile_lease` is additive. See
  [`docs/delivery-uncertain-reconcile-worker.md`](docs/delivery-uncertain-reconcile-worker.md).

### Added — wallet re-plan guard (`WALLET_REPLAN_GUARD`, default `log_only`)

- Closes the re-planning / new-key bypass at the wallet boundary.
  - **Dedup.** Keyed on `(wallet, tool, canonical argument hash)` across
    **all** permits, including the permit `POST /mcp` auto-mints when no
    `permit_id` is given.
  - **Velocity cap.** Wallet credits (integer minor units, `INCRBY`, no float)
    and calls per window, across all permits.
  - **Atomic.** Check-and-set is one Lua script on Redis (keys hash-tagged
    `amw:{wallet}:...`, so all of a wallet's keys share one cluster slot), or
    one critical section in the per-process fallback.
  - **Release.** A deterministic, uncharged failure atomically releases the
    lock and refunds the velocity. Success and `delivery_uncertain` keep both.
  - **Canonicalizer.** Sorted keys, NFKC, exact `Decimal` numbers, no global
    lowercasing or stripping. Case-folding applies only to fields listed in
    `REPLAN_CASEFOLD_FIELDS`.
  - **Modes.** `off|log_only|enforce`. `log_only` never blocks. `enforce`
    signs `wallet_duplicate_request` / `wallet_velocity_exceeded` denials, and
    a store outage is retryable `wallet_guard_unavailable`.
- The guarantee stays at-most-once dispatch, not exactly-once execution. See
  [`docs/replan-guard.md`](docs/replan-guard.md).

### Added — self-serve demo tenant (`POST /v1/demo/keys`)

- Anonymous visitors can mint their own demo credential (tenant=`"demo"`
  sponsor + agent wallets with synthetic out-of-thin-air credit, plus a
  wallet-scoped API key) and run the permit → invoke → receipt loop alone.
  Demo keys hold full permissions inside the demo tenant; containment is
  structural: tenant is inherited wallet-to-wallet and stamped onto keys at
  creation, permits and money movement refuse cross-tenant pairs, and a
  short route denylist keeps demo callers off fiat, credential-minting, and
  admin surfaces. Kill switch `ENABLE_DEMO_TENANT` (default off): off means
  issuance 404 plus every demo credential refused at authentication.
  Issuance carries per-IP/global/live-key caps, an Origin check, and
  deduplicated alerts. Visitors can rotate/revoke their own key; bootstrap
  admins get single-key revoke, revoke-all, and stats. Per-key tool
  allowlists (`api_keys.allowed_tools_json`, enforced at permit creation
  and invoke) ship as the general mechanism behind the optional
  `DEMO_ALLOWED_TOOLS`. Migration `046_demo_tenant_key_allowlist` is
  additive-only. See [`docs/demo-tenant.md`](docs/demo-tenant.md).

### Changed — permit `status` reports `expired` at read time

- Every serialized permit (`GET /v1/permits/{id}`, `/v1/permits`,
  `/v1/me/permits`, the permit in `/v1/permits/verify` and receipt
  evidence) now reports `status: "expired"` once `expires_at` has passed,
  matching `effective_status`. Storage is unchanged (still `active`), and the
  permit signature is unaffected (it signs a fixed `status: active`).
  Behavior change: a client that read `status == "active"` after the deadline
  now sees `expired`, which is what enforcement already did.

### Changed — `idempotency_key_reused` (`-32009`) carries request hashes

- The JSON-RPC conflict error on `/mcp` and `/mcp/messages` now includes
  `error.data.expected_request_hash` (stored hash of the key's original
  request, equal to the original receipt's `request_hash` on governed calls)
  and `error.data.received_request_hash`. Additive: code and message are
  unchanged; clients that compared the whole error object for equality will
  see the new `data` member. The REST `409` body is unchanged.

### Changed — standard `/mcp` returns `delivery_uncertain` as a tool result

- On `POST /mcp`, a lost upstream response (`delivery_uncertain`) is now a
  `tools/call` result with `isError: true`: text telling the model the
  outcome is unknown, that the gateway will not resend, and not to call the
  tool again before checking the downstream system; the signed receipt
  (top-level `receipt` and `_meta["io.agentmiddleware/receipt"]`); and
  `_meta["io.agentmiddleware/outcome"]` (`status: "unknown"`, the dispatch
  attempt, `idempotency_key_supplied`, `remediation`). It was a JSON-RPC
  `-32005` error, which is this surface's retryable code and commonly
  reaches the model as its message alone. A call sent without a client
  Idempotency-Key is told, in both the text and the remediation, that
  calling again is a new, separately charged call. Same-key replay is
  identical and never redispatches. `/mcp/messages`, REST, and the Python
  SDK are unchanged.

### Added — optional Jev risk advice

- `JEV_RISK_GUARD=off|log|enforce` (default `off`): pinned TypeSafe Jev
  `jev-1.13.0` advice after deterministic policy allows an invoke. Log mode
  never blocks; enforce mode reuses human approval for escalations and denies
  ungoverned calls with `jev_risk_review_required`. Vendor failures fail open.
  Redacted/truncated state leaves the gateway only after operator opt-in.
  Model/version/status evidence is retained in signed audit and receipt
  metadata, including upstream reconciliation. See
  [`docs/jev-risk-guard.md`](docs/jev-risk-guard.md).

The next release consolidates the accumulated trust-plane and public-product
work as `v1.3.0`. Create that tag only from the exact commit that passes the
full release gate; do not backfill a final `v1.2.0` tag.

### Added — SDK build config and TypeSafe research record

Follow-up to the 2026-10-02 QA fixes merged in #587, which deferred FE-001.

- **FE-001 — the unshipped TypeScript SDK builds as declared.**
  `awi_sdk/typescript/tsconfig.json` emits `dist/index.js` and
  `dist/index.d.ts`, the entrypoints `package.json` already advertised. The QA
  contract test for it now runs as an ordinary regression.
- **Upstream URL guard message names multicast.** The refusal text of
  `validate_upstream_url` now lists multicast addresses, matching the check that
  rejects them.
- **TypeSafe System One research record.**
  `docs/research/typesafe-system-one-2026-10-03.md` records the TypeSafe
  contract and where bounded model judgments do and do not fit this repository.
  `AGENTS.md` points implementers at it. Research only: no product code or
  dependency changes, and no new capability without the evidence `AGENTS.md`
  requires.

### Changed — duplicate guard observability and release gates

- **Durable duplicate-denial count**: `/health/duplicate-guard` now also
  reports `enforce_mode_denials_durable`, the number of denial receipts
  carrying `duplicate_request_new_key` across the service lifetime, and labels
  every metric's scope. The two existing counters stay process-local and still
  reset on restart. The count is `null`, with a reason, when no database is
  configured or the query fails, so the endpoint never drops the process-local
  counters it already served.
- **Rollout note required per migration**: a test fails when a migration at or
  after 040 ships without `docs/schema-NNN-rollout.md` naming the revision id it
  declares and carrying a rollback heading, and when any migration file is
  named outside the `NNN_name.py` convention. Boot refuses a database whose
  revision differs from the packaged head, so every migration retires the
  previously serving image; 040 crossed that boundary without a plan and needed
  a same-night compatibility release. `docs/schema-041-rollout.md` records that
  no image packaged at 040, including `34fbdb9` and the compatibility release
  `e18b0df`, can start once 041 is applied.
- **Railway IaC preserves `MCP_UPSTREAM_DUPLICATE_GUARD`**: production now sets
  the guard to `enforce`, so `.railway/railway.ts` lists it as `preserve()` and
  a `railway config apply` no longer proposes deleting it. `.env.example`
  documents the guard mode and window.

### Security — 2026-08-27 audit follow-up

Findings from the 2026-08-27 repository audit, each re-verified against the
current code before fixing. Every fix ships with a regression test that fails
on the previous code.

- **Production boots refuse the remaining local-only escape hatches**
  (#485, #486): `ALLOW_PRIVATE_NETWORK_TARGETS=true` (disables the outbound-URL
  guard's private-address checks), `ALLOW_UNSAFE_HOST_PYTHON_SANDBOX=true`, and
  a host `BEHAVIORAL_SANDBOX_PYTHON_BACKEND` (`unsafe_host`/`host`).
- **API keys**: `validate_key` looks keys up by the indexed `key_hash` instead
  of the non-unique 8-character prefix, so two live keys sharing a prefix no
  longer fail every request with a 500. A wallet key with `max_uses` or
  `expires_at` gets `403 bounded_key_cannot_mint` on `POST /v1/api-keys` and on
  rotate without `key_id` or naming any key other than its own, so a capped
  key cannot mint an uncapped sibling or adopt one's bounds. An emergency
  replacement requested by a wallet-scoped caller takes only that caller's
  own key's bounds.
  Liveness (status, use budget, expiry) is one rule everywhere; auto-rotation
  no longer mints an unbounded key when the wallet has no live key.
- **Preflight is operator-only**: `POST /v1/launch/preflight` requires a
  bootstrap admin key and no longer echoes a placeholder admin key's prefix.
- **`/health/dependencies`** returns only the exception class for a failed
  probe; driver messages (hosts, ports, roles) go to the server log.
- **Policies fail closed**: a corrupt `allowed_tools_json` /
  `allowed_service_categories_json` denies with `policy_constraint_corrupt`
  instead of reading as "unrestricted" (wallet policy and the IGA bridge).
- **Tool prices** must be finite and non-negative; a negative or infinite
  registration price is refused before any permit, quote, or ledger state is
  touched (`tool_price_invalid`).
- **Proof surfaces scoped to the owning wallet** (unmounted by default and
  refused in production, fixed anyway): media videos/clips, IoT devices,
  telemetry events/anomalies/auto-PR context, and RTaaS jobs/vulnerabilities.
  Foreign resources answer like missing ones (404, no owner id). RTaaS no
  longer stores target `auth_header` values.

- **Rate limiting and JWTs**: rotating a fresh `X-API-Key` per request no
  longer buys a new rate-limit budget on routes that never authenticate
  (public discovery, `/health/dependencies`, 404s): the shared per-client
  pre-auth reservation is handed back only when the auth layer accepted the
  credentials. Redis bucket keys are a domain-separated SHA-256 of the key,
  never the raw key. Internal JWTs must carry `exp`, `iat`, `iss`, `aud`,
  `sub` and `jti`, and a JWT in `X-API-Key` that fails verification no longer
  falls back to API-key lookup.
- **Notifications**: a failed Slack alert no longer writes the webhook URL
  (the credential) to the log; Slack and Resend failures log only the HTTP
  status and exception type. Permit-request approval cards link only an
  absolute `https` Sentinel `approval_url`; `javascript:`, `data:`, plain
  `http:` and relative values are dropped on store and never rendered.
- **Request bounds match storage**: permit and permit-request `max_credits`
  and `aggregate_value_cap` must be positive with at most 8 decimals and 12
  whole digits (a 9th decimal used to mint a permit whose signature never
  verified); `max_calls_per_tool` values must be integers of 1 or more; the
  permit nonce is at most 64 characters; float money fields (wallets, child
  wallets, service prices, top-ups, `/transfer`, policy limits) refuse
  Infinity/NaN and stay under their column limits; policy `risk_tier` must be
  low, medium or high and `name` at most 255 characters. An Infinity/NaN
  input now gets a 422 instead of a 500.
- **Quotes and child wallets**: `GET /v1/quotes/{quote_id}` answers 404 for
  another wallet's quote, the same as an unknown id, instead of a 403 naming
  the owner's wallet. New negative tests pin that a wallet key cannot spawn a
  child from, reclaim from, or read the swarm of another tenant's wallet.
- **Trust coverage gate** now measures `app.core.auth`, the API-key service,
  the audit chain, policy evaluation, governed metering, dev-key provisioning
  and every `CORE_TRUST_ROUTERS` module except the static and docs routers
  (83% locally against the 80% floor); a scope test fails when a core trust
  module is neither measured nor exempted with a written reason.
- **Proof surfaces scoped to the owning wallet** (unmounted by default,
  refused in production; a foreign resource answers like a missing one and
  bootstrap admins keep full access): protocol generations, with Oracle
  registration and discovery writes admin-only and `/crawl/batch` capped at
  25 URLs; content factory pipelines, pieces and campaigns, with the owner
  stored as the wallet id instead of the raw API key, `source_clip_id` and
  `source_url` mutually exclusive, and pipeline status persisted;
  `/v1/content` reads, which also refuse models other than the configured
  `LLM_MODEL` and return an audited 502 on provider failure; broadcast jobs;
  `/v1/ai` decisions, memory and heals; `/v1/sandbox` puzzle environments,
  whose two GETs now require authentication; red-team scans; agent comms,
  with ownership tied to the wallet or a key digest, no raw keys in durable
  state, and JWT callers no longer sharing one identity; AWI sessions, DOM
  sessions and RAG memories, with the owner filter applied before `top_k`
  and the `awi_rag_query` MCP tool reduced to a pointer at the scoped route.
- **AWI DOM bridge**: page-state extraction and action previews redact
  credential values, caller text in selectors is quoted, `page.evaluate` runs
  only a fixed scroll script with integer offsets, DOM session viewports are
  bounded to 320-3840 x 240-2160, and the outbound URL guard fails closed
  (`dns_resolution_failed`) when a hostname cannot be resolved. The external
  adapter runs the governed `/v1/awi/execute` call before the website's
  side-effecting call, never sends the middleware key to mapped routes, and
  refuses absolute route URLs. A governed `200` whose `status` is not
  `success` (`paused` by a human, `passkey_required`, `max_steps_reached`,
  `error`) returns `success: false` and the website route is never called.
- **Dormant auth and KYC**: WebAuthn checks for high-risk AWI actions require
  user verification; `/v1/auth/refresh` claims the old token with one atomic
  conditional UPDATE, so concurrent refreshes cannot fork the chain; KYC GET
  returns 404 for another wallet's verification; KYC sessions accept only
  Stripe's document types and an `https` `return_url` (`http` for localhost).
- **Auto-PR, sandbox and planner**: the auto-PR runner and workflow fail when
  the API key is missing or rejected (the `dev-key` fallback is gone) and the
  endpoint reports `simulated` instead of a fake PR URL; behavioral-sandbox
  environments refuse loader, interpreter and PATH-like env vars and
  over-long names; planner requests reject NaN and Infinity, including
  numbers nested anywhere in the untyped `task_context` (the
  `candidate_actions` costs, latencies and risks the planner budgets with).
- **Webhooks and audit summaries**: `POST /v1/webhooks/stripe/identity`
  returns 400 instead of 500 on a forged, stale or unparseable
  `Stripe-Signature` (`stripe.SignatureVerificationError` is not a
  `ValueError`; it was fail-closed either way). `GET /v1/audit/summary` and
  `GET /v1/audit/events?summary=true` count in SQL over every matching event
  instead of tallying a 10,000-row read, so `total`, `by_event`,
  `by_outcome`, `by_wallet`, `ok` and `failed` are exact at any table size;
  the one bucket read from metadata JSON, `by_policy_reason`, carries an
  additive `by_policy_reason_truncated` flag whenever its row cap left
  events out.
- **Proof scripts exit non-zero on the failures they detect**:
  `attack2_budget_postgres.py`, `attack2_mechanism_sqlite.py`,
  `stress_test_live.py`, `agent_self_credential_proof.py` (the scope-denial
  invariant is no longer skipped by default) and `adversarial_battery.py`
  (now behind the same live-target guard as the other live scripts: HTTPS
  required, the production origin needs `--confirm-production`) fail the
  process on their own measurement instead of printing and exiting 0.
- **Migration 041** (`041_scrub_content_owner_keys`, data-only): blanks
  `content_pipelines.owner_key` and `content_campaigns.owner_key` values that
  are not a known wallet id, which is what legacy rows stored the raw API key
  as. Run `alembic upgrade head`; the downgrade is a no-op.

### Documentation
- Root and strategy docs reconciled with the code: the version badge marks
  v1.3.0 as unreleased, `PRODUCT_STRATEGY.md` corrects the x402 statement
  (dormant facilitation router, not a settlement rail), `key-management.md` no
  longer describes a nonexistent signing-key rotation route as current, and
  stale plans/reviews/PR artifacts carry a dated "historical" banner.

- Operator docs (failure semantics, troubleshooting, demo instance, threat
  model, OWASP ASI04, Railway CORS, MCP registry) now match the code.
  `server.json` no longer advertises the disabled `/mcp` remote, so the
  publish preflight fails closed until the SOP changes; `ALERT_FROM_EMAIL`
  defaults to empty; new tests pin the `permit_required` idempotency
  semantics, the troubleshooting error headings and the registry manifest.

### SDKs and integrations
- **b2a_sdk**: replay-safe `charge()` and `@billable` through idempotency
  keys, `daily_limit=0` honored, `@monitored` no longer ships exception text
  or tracebacks by default, read-only `api_key`, and `execute_awi_action()`
  sends the required permit and idempotency headers. Details in
  `b2a_sdk/CHANGELOG.md`.
- **framework_integrations**: the legacy LangGraph and LlamaIndex tool
  factories now await the async client and send real requests;
  `get_crewai_tools` raises `NotImplementedError` pointing at the governed
  wrappers. Breaking: `B2AClient.charge(amount, description)`, which always
  got a 422, is replaced by `charge(service_category, units=1.0,
  description="", *, idempotency_key, request_path=None)`.
- **Wrappers**: the replay tests run against an idempotent mock gateway and
  assert one permit, one charge and a conflict on changed arguments;
  `ast.literal_eval` replaces `eval`; every wrapper pins `b2a-sdk>=0.4.0`,
  the first release with the trust-loop API they use.

### Tests
- Core trust tests now fail on a broken implementation: a barriered
  `max_calls_per_tool` CAS race, behavioral `/mcp/tools` pagination, a
  `clean_database` schema-drift guard, a trust-boundary guard that also
  scans function-body imports (`mcp.py` now imports
  `permit_constraints_snapshot` through the `app.trust` facade), pinned
  key-confusion, wildcard `recipient_domain` and tampered-permit outcomes,
  proof-on discovery tests that no longer skip, and the Postgres rapid-fire
  accounting test running in `postgres_trust` CI.

### Fixed
- **Duplicate guard hardening**: The cross-key duplicate guard (`MCP_UPSTREAM_DUPLICATE_GUARD`) now validates its mode at startup using a strict enum (`off`, `log`, `enforce`). Typos such as "enforced" are rejected at boot rather than silently falling back to permissive behavior. Invalid modes raise `ValidationError` during config construction.
- **Duplicate guard observability**: Added `/health/duplicate-guard` endpoint (admin-only) exposing the current mode, configured window, and counters tracking how often log mode would have blocked a request (`log_mode_blocks`) and how often enforce mode actually blocked one (`enforce_mode_blocks`). Does not expose request contents or secrets. Requires bootstrap admin authentication.
- **Per-permit duplicate window**: Permits can now specify `repeat_window_seconds` to override the global `MCP_UPSTREAM_DUPLICATE_WINDOW_SECONDS` for that permit. The field is validated (must be positive and ≤ 365 days), nullable, optional, and included in the permit signature when set. Existing permit signatures remain valid.
- **PostgreSQL concurrency proof**: Parallel identical new-key calls under `enforce` mode now produce exactly one dispatch and one charge, verified by a new concurrency test (`test_duplicate_guard_postgres_concurrency.py`) running in the `postgres_permit_concurrency` CI job. The test proves N racing calls yield 1 success receipt, N-1 `duplicate_request_new_key` denials, 1 ledger debit, and 1 upstream dispatch.
- **SECURITY_LIMITATIONS.md correction**: Corrected the claim that remote tools refuse `max_calls_per_tool`. That constraint has been supported since 8c95229 (PR #476). Only `aggregate_value_cap` is still rejected on the upstream path.

### Changed
- **License change**: the core (everything outside `b2a_sdk/`, `awi_sdk/`, `framework_integrations/`, `wrappers/`, and `examples/`) moves from MIT to the Business Source License 1.1 with a four-year change date back to MIT; the SDK directories stay MIT. Versions published before this change remain MIT. See `LICENSING.md`.
- **Default duplicate guard mode unchanged**: The default remains `log` (observe-only). Operators wishing to enforce duplicate blocking must explicitly set `MCP_UPSTREAM_DUPLICATE_GUARD=enforce`.

### Removed
- **Internal IP and deal-room documents** (`docs/ip/`, `docs/invention-inventory.md`, `docs/data-room-corrections-2026-08-26.md`, `docs/reality-check-2026-09-01.md`) are no longer part of the public tree.

### Technical Note
- **Migration required**: Alembic revision `040_permit_repeat_window` adds the nullable integer column `permits.repeat_window_seconds`. Upgrade the database with `alembic upgrade head` before starting the API. For an unstamped legacy database, first verify and stamp its exact existing revision; do not stamp `head` to bypass migration. The duplicate guard reads the persisted column, and permit signing includes its value only when set; existing permits with `NULL` retain their previous signed payload. Startup rejects existing schemas missing this column, including unstamped legacy databases.

### 🧪 Failure lab: the lost-response fault measured against a correct baseline

- **`make failure-lab`** runs one vendor-payout workflow against one injected
  fault — the downstream executes, then its response is lost — across the
  existing integration (no idempotency key), a correctly used native
  idempotency baseline, and the gateway with the fault at either hop. The
  gateway side is the real `UpstreamMcpAdapter` registered through
  `register_configured_upstream_mcp` against a real in-process Streamable
  HTTP MCP server, with the fault injected below the adapter at the HTTP
  transport, so a response lost after the durable dispatch claim is the
  adapter's own `delivery_uncertain`, not a stand-in. Downstream effects are
  counted by a record the gateway cannot reach, and gateway dispatches at the
  downstream's HTTP layer, never from the gateway's own rows.
- **The report is required to say when the baseline already handles the
  fault, and it does:** a client that persists its key against a downstream
  that honors it pays once with no gateway involved, and the lab fails if it
  ever measures the gateway beating that baseline on effect count. What the
  gateway measurably adds: one payout and one debit when the downstream has
  no such control, the confirmation and signed receipt the agent lost
  recovered by retrying the same key, and an ambiguous dispatch that is
  receipted, charged once, and never repeated. The failure every
  configuration shares — an agent that restarts with a new key pays twice —
  is measured and printed under "Remaining limitations" on every run.
- Every expectation is asserted and `tests/test_failure_lab.py` runs the lab
  in CI. A run writes `report.txt`, `report.json`, `events.jsonl`,
  `effects.jsonl`, `config.json`, and the throwaway gateway database to
  `data/failure-lab/<run>/`; no artifact carries a key, the admin key, the
  upstream bearer, or the signing seed. Design, one recorded run, and limits:
  `docs/failure-lab.md`.

### 🔒 API origin now sends CSP and `Cache-Control: no-store`

- **Reviewer nits from the second black-box battery, closed.** The API origin
  already sent HSTS, `nosniff`, and `SAMEORIGIN`. It now also sends a
  `Content-Security-Policy` (`default-src 'none'` on JSON; inline-CSS-only on
  first-party HTML; jsDelivr plus inline boot script on `/docs` and `/redoc`)
  and `Cache-Control: no-store` on tenant-sensitive paths. Public discovery
  stays cacheable. The 120 req/min limiter was already on auth-gated routes;
  a 40-request burst drawing zero `429`s is the documented ceiling, advertised
  on counted responses including `401`s.
- **The docs CSP allows what ReDoc actually loads.** `redoc.standalone.js`
  parses the spec in a Web Worker built from a `blob:` URL, and `worker-src`
  falls back to `script-src`, which does not allow `blob:` — so the first
  policy left `/redoc` blank rather than merely unstyled. `worker-src blob:`
  plus the Google Fonts origins FastAPI's stock ReDoc page links are now in
  the policy, on those two HTML paths only.

### 🔒 Rotating an invalid API key no longer mints a fresh rate-limit budget

- **The pre-authentication bucket is now bounded.** `RateLimitMiddleware`
  picks its bucket from the caller-supplied `X-API-Key` header, before
  `verify_api_key` has had a chance to reject it, so a caller sending a
  different invalid key on every request was handed a fresh 120-request
  budget each time — an unbounded amount of authenticated-route traffic from
  one client. Every request whose credentials the app refuses is now also
  charged to one shared per-client bucket at ten times the per-key limit.
  - **Refused is `401` or `403`.** An unknown but well-formed key — what a
    rotating caller actually sends — is answered `403 invalid_api_key`, so
    counting only `401`s would have missed the vector it was written for. The
    auth layer marks its authentication failures with an internal header that
    the limiter reads and strips, which keeps an authenticated caller denied
    on scope (`wallet_access_denied`, `insufficient_scope`) out of the bucket:
    in a trust plane, denials are ordinary traffic, not abuse.
  - **The budget is reserved before the request runs** and handed back unless
    the credentials were refused. Reading it and charging afterwards would let
    every request already in flight pass the same read, bounding only callers
    who arrive one at a time.
  - A key the deployment accepts leaves the bucket exactly as it found it. The
    in-memory fallback also sweeps buckets that have nothing left inside the
    window, so rotated key values no longer leave a list behind per value for
    the life of the process.
- **Published rate-limit discovery no longer claims one backend's algorithm.**
  The shared Redis limiter counts fixed 60-second buckets; the in-memory
  fallback counts a rolling 60 seconds. `rate_limits` publishes the budget,
  the window length, and now `window_accounting`, instead of a "fixed window"
  that was only true on one of the two paths.

### 🔒 `aggregate_value_cap` now counts in-flight permit reservations

- **A local cap is no longer a settled-receipt check that concurrent
  reservations can walk around.** The reservation `UPDATE` that already
  bounds `max_credits` now also requires
  `spent_credits + floor_excess + amount <= aggregate_value_cap`, so a
  first invoke that has reserved budget but not yet written its receipt
  is visible to a second distinct-key invoke. A miss classifies as
  `permit_aggregate_value_cap_exceeded` ahead of `permit_budget_exceeded`.
  `reserve_budget` (the AWI HTTP path) applies the same predicate. Receipt
  history remains a floor so a charged call whose reservation was later
  released is not forgotten. The configured upstream path still refuses
  the constraint before reserving or dispatching.

### 🔒 A lost SQLite write conflict no longer wedges the governed money path

- **A contended debit is now a reason the caller can act on, not an
  unclassified failure.** Under genuine concurrency on the shipped SQLite
  posture, the governed charge could lose its WAL snapshot at the velocity
  write and escape as `-32603 internal_error` with only a correlation id. The
  visible symptom was the least of it: nothing had been charged, but the permit
  reservation and the `in_progress` idempotency record were both committed and
  neither self-heals, so a caller that followed the retry advice in
  `docs/failure-semantics.md` got `idempotency_in_progress` forever against a
  reservation it could never spend. The governed charge transaction now
  restarts on a transient conflict — the only cure SQLite offers, since
  `SQLITE_BUSY_SNAPSHOT` deliberately bypasses `busy_timeout` — and on
  exhaustion it hands back the reservation, frees the key, and answers
  `-32005 ledger_write_contended`. The classifier and the retry move to
  `app/core/resilience.py`, shared with the permit writes that already worked
  this way. Retry is scoped to the governed path: standalone velocity commits
  in its own transaction, and restarting that would double-count the spend cap.

- **The same defect is fixed on the AWI HTTP route**, where it was worse: any
  charge exception stored a terminal `charge_failed`, freezing a momentary lock
  into a permanent denial that every later retry of that key replayed. Contention
  there is now recorded as `ledger_write_contended`, so an operator can tell a
  lost write conflict from a substantive failure of the charge. The key itself
  stays closed on that route rather than being freed, for the reason set out
  below — that route runs its action before the charge.

- **`tests/test_adversarial_five_claims.py` was right and was dismissed.** That
  gate had been failing about one run in three and was written off as a flaky
  timing test; it was reporting this defect in the only vocabulary it had left,
  after #402 correctly stopped echoing driver text and thereby blinded its
  `"locked"` heuristic. It now names `ledger_write_contended` explicitly and
  asserts that no response is ever `internal_error`, so the next reader widens
  nothing and reads the traceback instead.

- **A contended remote charge releases its reservation exactly once.** The
  reservation a remote call holds is attempt-keyed: it belongs to the prepared
  dispatch checkpoint, and the only legal release is
  `release_dispatch_budget_once` after that attempt reaches a terminal state.
  Releasing it by hand as well would decrement the same reservation a second
  time when reconciliation — or, failing that, the stale sweep — finalizes the
  attempt, handing a permit back credits nobody reserved and letting it spend
  past its cap. The contended-charge path now takes the same pre-dispatch
  reservation back atomically with deleting the prepared row -- the one
  primitive that re-proves the attempt never claimed, never dispatched and
  never charged, which is exactly what this failure guarantees. Reconciling the
  attempt instead would have been safe for the money and wrong for the caller:
  it publishes a terminal outcome, so momentary contention became a permanent
  verdict on the remote path while the local path answered the same fault as
  retryable. Both paths now answer `ledger_write_contended` and leave the key
  usable, and removing the prepared row also removes the foreign key that had
  made the key impossible to free.

- **A capped permit survives a contended call.** `authorize_and_reserve`
  increments the `max_calls_per_tool` counter atomically with the budget, so a
  compensation that returned only the credits left the use consumed. On a path
  whose whole answer is "retry this key", that was the difference between a
  retry that works and one denied `permit_max_calls_exceeded` for a call that
  never ran — on a cap of one, a single lost write conflict ended the permit.
  The per-tool call is now released alongside the budget, and so is every other
  local reservation the governed MCP path hands back: the lost-quote denial and,
  most damagingly, the insufficient-funds denial, whose whole point is to tell
  the caller to fund the wallet and try again. All three now go through one
  helper that releases both halves, each guarded on its own so a release that
  loses its writes can neither replace the denial the caller actually needs nor
  stop the other half from running.

  Two neighbouring paths were checked and deliberately left alone. The remote
  reservation now holds a per-tool use via `call_slot_reserved`. The slot is
  released only when the attempt was never dispatched (`dispatched_at IS NULL`):
  a pre-dispatch error that abandons the prepared attempt releases the slot,
  but any attempt that claimed dispatch keeps its slot consumed, including
  `delivery_uncertain` and post-dispatch `returned_error` states. The
  refund-after-tool-error path keeps its use consumed on purpose: the tool did
  run there, and the counter counts invocations, not charges.

- **An enterprise use is given back only once the refusal is proven to have
  dispatched nothing.** `enforce_tool_call` records a use atomically with its
  ALLOW, before every pre-dispatch gate, and `release_tool_use` is its
  compensation partner — without it a `max_uses=1` principal is locked out
  forever by a single refusal that charged nothing. Only the insufficient-funds
  denial called it; the lost-quote and write-contention refusals did not, and the
  contention one is the sharpest because its whole answer is "retry this key".
  All three now release it.

  Where in each path matters as much as whether. The release runs *after* the
  local/remote split, never before: on the remote path a dispatch conflict means
  another durable owner may still send the call, and handing the budget back at
  that moment would let that invocation escape its `max_uses` and velocity caps
  entirely. On the conflict path the use is deliberately left spent — cleanup
  could not prove the attempt effect-free, so the conservative answer stands and
  reconciliation owns the outcome.

- **A contended audit chain is named, and answered differently depending on
  whether the call ran.** `append_chained_audit_event` retries a contended
  per-wallet head 64 times; its final attempt used to re-raise `_HeadConflict`,
  private to that module, so every caller saw an unclassified failure, and the
  trailing `raise RuntimeError("audit_chain_head_contention")` was dead code the
  loop could never reach. Exhaustion now raises `AuditChainContendedError`,
  chaining the cause. Only a genuine loss is renamed — a persistent
  `IntegrityError` no retry could clear keeps its own type.

  A refusal that ran nothing answers it as retryable `-32005`, alongside
  `idempotency_in_progress` and `ledger_write_contended`. No audit write past
  the charge does: they audit after the tool ran and the wallet was charged, so
  "retry" would invite a second execution, and it cannot be softened into a
  success either — `create_receipt` takes the audit event's id, so no audit
  event means no signed receipt, and `reconcile_stuck_records` can only complete
  a stuck record when a receipt exists. Those losses keep failing unclassified,
  which is the honest answer.

  Which side a site is on is now stated at the site. `_audit_mcp_invocation`
  takes a required `effects_committed`, with no default, and converts its own
  loss when the answer is yes. Guarding the finalize loop alone had left the
  upstream post-charge helpers and the local refund-succeeded path free to hand
  a caller who had already run and paid a `-32005`; on the upstream path that
  invites a second send of a call the partner had already executed. A parameter
  every call site must answer makes inheriting the wrong side by omission
  impossible rather than merely unlikely.

  The retryable answer also has to name a retry the caller can make. A governed
  refusal holds an open idempotency record, and reconciliation deliberately does
  not delete uncharged local records, so a record left in progress met every
  retry of that key with `idempotency_in_progress` — permanently. The record is
  released before the `-32005` is answered; anything it could have carried means
  the loss was not pre-effect and never reaches that path.

  That release is pinned to the record the invocation was actually granted, by
  the id its begin returned. A call refused `idempotency_in_progress` never held
  one and audits that refusal like any other, so releasing on (wallet, endpoint,
  key) alone would delete the *winner's* live, uncharged row while the winner ran
  on — freeing the key to execute and debit the same call a second time. Those
  coordinates name whichever row holds them now; only the granted id names the
  caller's. `IdempotencyService.abandon` takes an `expected_record_id` for this,
  and treats a mismatch as a no-op: the row moved on and there is nothing left to
  release.

  Classification also moved ahead of the retry budget. A fault no retry could
  clear — `no such table`, a real constraint violation — used to burn all 64
  attempts and their backoff before propagating unchanged, so a deterministic
  error arrived as a stall on a request path holding a charged wallet open. An
  `IntegrityError` is now retried only while a race could still explain it:
  both races that produce one legitimately resolve on the very next pass.

  And no later than the proof, either. On the remote insufficient-funds path
  the proof is `complete_pre_dispatch_failure` driving the attempt terminal;
  the budget release that follows is independently fallible, and its failure
  is reconciliation's to repair. The enterprise counters are process-local and
  nothing downstream repairs them, so the use is handed back between the two
  steps — a budget release that then fails no longer leaves a `max_uses=1`
  principal denied until restart for a call that provably never ran.

- **The AWI route closes the key it cannot safely reopen.** Freeing the
  idempotency key and inviting a retry is right on the governed MCP path, where
  the charge precedes execution. It is wrong on AWI, where every governed route
  runs its action *first* — live Playwright DOM commands, RAG indexing, WebAuthn
  challenge consumption — none of them deduped on the key. A contended charge
  there now completes the record instead, carrying `ledger_write_contended`
  through so contention stays distinguishable from a substantive charge failure.
  The action ran unbilled; that cost is accepted deliberately, in preference to
  running it twice. Reservation releases on this route are also guarded
  individually, so a release that loses its own writes can no longer prevent the
  record from being closed or escape as an unclassified 500.

### 🛎️ The public site answers the questions a buyer actually asks

- **The landing page names one scenario, one brand, and one number, and says
  what a credit is.** The page metered calls while its own limitations section
  refused production settlement, and never reconciled the two; it opened on a
  permit payload before a cold reader knew why they should care; it exposed
  three names (the product, the domain, and the calendar host named in a
  footnote); and it published nothing at all about what a gateway sitting in
  the execution path costs in time. So: the hero opens on a concrete action (an
  agent retries a timed-out customer refund and the refund runs twice) before
  any JSON; a paragraph beside the wedge line defines a credit as a closed-loop
  metering unit on an operator-provisioned wallet, names the case where a
  caller pays without a proven downstream effect (once the gateway has
  committed to sending it can no longer prove the tool did not run, so a
  timeout or crash from that point stays charged, for the incentive reason
  given in `docs/failure-semantics.md`), and states plainly that turning
  credits into
  invoices or settlement is out of scope by design; the
  booking note names the product and the accountable contact and never the
  calendar host behind the link; and the footer's hostname line is gone from
  every page, so the domain lives in URLs where it belongs. The refusal strings
  are untouched — the fix for a tension between two honest claims is a third
  sentence, not a softer one.

- **The governed-path panel counts forwards, and publishes its own latency.**
  The recorded loop rendered its steps in run order while labelling them by
  loop stage, so the one section whose job is demonstrating rigour read 05, 08,
  07, 06. The transcript now keeps loop order — the offline receipt check (06),
  then the audit chain (07), then the denial (08) — and a test pins the
  rendered numbering so a re-record cannot reintroduce the jumble. Beside it,
  `scripts/demo_trust_plane.py` times a hundred fresh governed calls under
  their own key and permit, and the build renders the p50 and p95 from the
  recording like every other number on the page. The caveat travels with the
  figure: it is measured in-process against local SQLite with a stand-in echo
  tool, so it is a reference point for the gateway's own handler time, not a
  production latency, and the pilot still records the partner's own. The build
  refuses a transcript without the block rather than shipping a blank panel.

- **The arcade no longer sits under the security-disclosure link.** `HUMANS:
  PRESS START` closes the page's content instead of the footer. The joke earns
  its keep; landing it immediately beside `Report a vulnerability` told a
  security reader two contradictory things at once.

### 🧩 OpenAI wrapper: the model's `tool_call.id` is the operation identity

- **`wrappers/openai-agent-middleware` drives OpenAI function calling and the
  Responses / Agents SDK through the governed permit → invoke → receipt
  loop, and never invents a replay key.** Every tool call OpenAI emits
  carries an id that is assigned once and lives in the transcript the
  application already persists, so a retry of the same call after a dropped
  connection, a crashed worker, or a resumed run carries the same id. The
  runner derives the trust plane's `Idempotency-Key` from it (`oai-<id>`),
  writes that derivation to an `OperationKeyStore` before the first network
  call, and refuses a tool call that has no id rather than minting a key
  that would turn the retry into a second charged action. One permit is
  issued per `(run_id, tool)` under a stable key with its `expires_at`
  recorded before the request, so a retried permit request is byte-identical
  and the server replays it instead of rejecting it. Source-only like the
  other wrappers, no `openai` dependency (it accepts the SDK's tool-call
  objects and plain dicts), and not exercised against a live OpenAI model
  in this repository's CI. `tests/test_openai_wrapper_trust_loop.py` drives
  the runner against the real application in-process: a retried tool call,
  including from a resumed process on the same store, returns the original
  signed receipt, and the wallet is debited once per distinct tool call.
- **`tests/test_mcp_legacy_envelope_validation.py` docstring corrected.** It
  listed a missing `jsonrpc` member as refused; only a stated version other
  than `"2.0"` is refused, and the version-less legacy envelope stays
  accepted, as the module's own control test pins.

### 🔒 Transport hardening on top of the replay-key, envelope, and strict-parse fixes

- **Every explicitly supplied key source is read.** `POST /mcp` treats a
  legacy-shaped `params.mcpContext.idempotency_key` as a key source
  (validated and conflict-checked like the header and `_meta`) instead of
  silently running such a call un-keyed twice; a non-object `mcpContext`
  is invalid params. An `Idempotency-Key` header is decoded as UTF-8 and
  nothing else, on the MCP and governed AWI surfaces alike: a non-ASCII key
  no longer conflicts with the identical key sent in the body or trips the
  control-character check on its continuation bytes, and a header whose
  bytes are not UTF-8 is refused (`idempotency_key_not_utf8`) rather than
  read as latin-1, so two different wire values can never alias to one key.
- The adapter recognises a JSON-RPC envelope by its protocol members
  (`method`, `jsonrpc`) and otherwise unwraps only an object with no
  top-level tool `name`, so a `tools/call` whose params contain a key named
  `params` is no longer misrouted while an envelope that also carries a
  stray top-level `name` still is one. A legacy REST invoke whose
  `arguments.wallet_id` is not a string is a 400, not a validation error
  raised inside the handler.
- Site: the machine-pointer files (`llm.txt`, `llms.txt`, `llms-full.txt`)
  render the published receipt's issue date from the bundle at build time
  like the HTML pages do, instead of describing it as live gateway proof;
  the optional booking-block markers accept CRLF line endings and a closing
  marker at end of file. (`tests/test_mcp_transport_hardening.py`,
  `docs/failure-semantics.md` "What counts as a key".)

### 🔒 A present-but-unusable replay key is refused, never replaced

- **`POST /mcp` no longer generates a key on the caller's behalf when the
  caller sent one it cannot use.** An `io.agentmiddleware/idempotency_key`
  metadata entry or `Idempotency-Key` header that is not a string, blank,
  longer than 128 characters, or carrying control characters used to fall
  through to a fresh generated key, so identical retries carrying the bad key
  executed and were charged again (an independent review measured two debits
  for one intended action). Such a key is now refused with invalid params
  (`-32602`) and a machine-readable `reason_code` before a permit is minted,
  anything is metered, or anything is dispatched. The limit is 128 because
  that is the width of the durable `idempotency_records.idempotency_key`
  column (and the SDK's own bound); the metadata parser's former 256 could
  never be stored on PostgreSQL.
- **Two key sources must agree.** A header and a body key that differ are
  refused as `idempotency_key_conflict` instead of one silently winning; the
  same key in both places (what the Python SDK sends) keeps working.
  Repeated `Idempotency-Key` headers follow the same rule.
- **Absent stays absent.** No key anywhere, or a JSON `null` entry, is still
  an un-keyed call: a generated key on `/mcp`, `idempotency_key_required` on
  a governed `/mcp/messages` call. The contract is now pinned by tests in
  both directions and documented in `docs/failure-semantics.md`.
- **Legacy `POST /mcp/messages` validates the JSON-RPC envelope before reading
  it.** A body that is an array, `null`, a string, or a number, a non-string
  `method`, array `params`, a non-object `mcpContext` or `arguments`, or a
  non-string identifier inside `mcpContext` used to reach `.get` and surface
  as HTTP 500. They now return a controlled JSON-RPC error (`-32600` or
  `-32602`) with a safe echoed `id` (`null` when the request's id is not a
  string, number, or null), and — proven with a valid permit in hand —
  execute nothing and debit nothing. The same shape check runs inside the
  governed adapter seam, so every transport gets it. The REST
  `/mcp/tools/{service_id}/invoke` path applies the same key rules and
  answers HTTP 400.
- **The governed AWI HTTP routes hold the same contract.**
  `begin_awi_http_governed` — behind `POST /v1/awi/execute`,
  `passkey/challenge`, `passkey/verify`, `dom/sync`, `rag/index`, and
  `rag/query` — refused only an absent or blank `Idempotency-Key`, then
  stored `key.strip()` as the replay identity, so `' k'` and `'k'` collapsed
  into one record and the second call replayed the first receipt instead of
  running; it applied no length cap, so a key wider than the 128-character
  store column passed permit validation and reached the database; and it
  read the header through a single-value parameter, so a second line
  carrying a different key was never seen (adversarial verification of the
  contract above, 2026-09). Every header line now goes through the shared
  `resolve_client_idempotency_key` and the key is used verbatim: no header
  is still `idempotency_key_required`; a present-but-unusable one, or two
  lines that disagree, is HTTP 400 `invalid_idempotency_key` with the same
  `reason_code`, `source`, and `remediation` fields plus the governed
  `tool`, ahead of permit validation and before any record is written. A
  blank header is therefore now `idempotency_key_blank` rather than
  `idempotency_key_required`. Trimming was dropped on purpose: the Python
  SDK trims client-side before sending and no first-party caller sends a
  padded key, so server-side trimming only merged distinct client keys. The
  handlers declare the header as a list so FastAPI delivers every line
  (these proof-surface routes are not part of the exported core
  `docs/openapi.json`, which is unchanged). `tests/test_awi_http_governance.py`
  covers the absent, blank, over-long, control-character, conflicting, and
  padded cases beside a valid-key replay control at the store width.
- **Both MCP transports parse the body strictly, so a call can no longer
  charge and then fail to answer.** Python's parser accepts `NaN`,
  `Infinity` and `1e400`, and a JSON `"\ud800"` escape decodes to a lone
  surrogate; the response serializer refuses all of them — *after* the
  governed tool had run and the wallet had been charged, so the caller saw
  HTTP 500 for a call that happened and a keyed retry 500'd again on the
  replay (an independent security review reproduced the surrogate case on
  both `POST /mcp/messages` and `POST /mcp`). `POST /mcp/messages` now
  reads the raw body, applies the standard endpoint's 100-level nesting
  guard (shared from one definition; deep nesting previously raised
  `RecursionError` → 500 on Python 3.11), parses with non-finite numbers
  refused, rehearses the response encode to catch unpaired surrogates, and
  answers HTTP 400 `Invalid JSON` — the same status a non-UTF-8 body now gets
  instead of an unhandled `UnicodeDecodeError`. An envelope that states a
  `jsonrpc` version other than `"2.0"` (a `"1.0"` request used to reach
  dispatch) is `-32600`; a version-less envelope is still accepted, as this
  route always has. `POST /mcp` runs the same strict parse on the raw bytes it already
  buffers for the depth guard: an unechoable body is `-32600` and a
  non-UTF-8 body is `-32700`, both HTTP 400, where the SDK previously
  answered 500; syntax errors are still the SDK's own `-32700`.
- **`GET /health` now publishes `build_provenance`** alongside `commit_sha`,
  the same field `/health/dependencies` already carried, so the liveness
  probe alone can tell a trustworthy-but-behind deployment from a stale stamp.
  `docs/deployment-verification-checklist.md` records the 2026-09-05 reading
  (production at `2880ca7`, `stamped`, eleven commits behind `main`) and the
  steps that must precede any "this fix is live" claim.

### 🌐 Site: pilot intake is email-first

- **The primary CTA on every page is "Start a pilot by email"** (the
  configured `PUBLIC_CONTACT_EMAIL`); the secondary is "Run the local proof".
  The pilot section explains the three things to send in plain terms — the
  tool or action, what goes wrong on retry, and how you currently check
  whether the action happened — and asks for synthetic or redacted examples
  only. A call is offered only when a scenario needs one.
- **`PUBLIC_BOOKING_URL` is optional.** The build gates on the accountable
  name and monitored address alone. A configured booking link renders as a
  secondary "Book a call if your scenario needs one" link inside
  `<!-- booking:start -->` … `<!-- booking:end -->` blocks; without one the
  blocks are removed whole, so no page ships an empty `href`, an unresolved
  token, or a `booking_click` hook. A supplied link is validated exactly as
  before.
- **The published receipt is described as what it is.** Both the landing
  proof section and `/proof/` name the day the sample receipt was issued
  (read from the receipt's own signed claims at build time), call it a
  historical sample, and say that verifying it is not a test of the
  deployment running today. The verifier panel is titled "published sample
  receipt" rather than "live receipt".

### 🌐 Site: the arcade treatment steps back to the footer

- **The public site drops the full 8-bit chrome.** `site/styles.css` is
  rewritten as the "ledger night" system: Instrument Serif headlines,
  Libre Franklin card titles, Public Sans body, IBM Plex Mono for every
  label and receipt row; hairline borders, soft corners and soft shadows;
  no CRT scanlines or vignette, no hard-offset shadows, no stepped
  transitions, no pixel upscaling of the particle field, and font
  antialiasing back on. The palette moves from CRT purple to a deep navy
  ink with the same gold seal accent; the operator index, the approval
  card, the favicon, the social card and the particle field's ground are
  re-resolved to the new tokens so the palette guards still hold.
- **The waiting room keeps its cabinet.** The pixel tokens `arcade.css`
  is built on (`--px`, `--edge`, the hard shadows, the pixel display face,
  the zero radius) are now declared on `.arcade-overlay` itself, so the
  arcade is unchanged behind its `HUMANS: PRESS START` control — which is
  the one place the page still wears the pixel face.
- **The governed loop is shown as evidence, not described.** The homepage
  hero pairs the headline with a terminal panel replaying permit → invoke →
  replay → verify, and the "Governed path" section is the full annotated
  transcript. Every line is rendered at build time from
  `site/proof/transcript.json`, which `scripts/record_site_transcript.py`
  (`make site-transcript`) records from a real `make prove-trust-plane` run
  with credentials redacted; the proof section prints the SDK verifier's
  real stdout for the published receipt, and the build refuses a transcript
  whose verdict is for a different receipt than the one published.
- **Resolved surfaces follow.** `static/dashboard.html` sheds its inlined
  Press Start 2P and pixel chrome for the same hairline system on system
  fonts; `social-card.svg`/`.png` are redrawn in the page's own faces; the
  pixel font is no longer preloaded; the `?v=gateway-14` cache token is
  bumped on every page.

### 🧹 One supported production configuration path

- **Selected Railway API settings now have a reviewable IaC owner.** The
  deprecated root Config as Code file is replaced by
  `.railway/railway.ts`, pinned to Railway SDK `3.11.0`. Its stable named
  partial owns the API build, health check, placement, domain, and variable-key
  presence; it omits the stale GitHub source binding and all data/partner
  resources, and preserves all 30 existing API variable names plus the
  optional `SENTINEL_API_KEY` name without storing or creating their values.
  Restart fields deliberately remain provider-owned: Railway CLI `5.43.3`
  re-proposes the documented `ON_FAILURE`/10 defaults when they are explicit.
  Omitting them removes that known explicit-field false drift and is the
  candidate convergent representation, but it accepts provider-default risk.
  A fresh disposable plan/apply/second-plan proof remains required before
  activation; CLI/SDK upgrades require repeat validation, and any actual
  restart delta remains an abort. An offline fail-closed graph check now runs
  in the trust release gate under Node 24. Production plan/apply and source
  disconnection remain a separately authorized maintenance operation;
  `railway up` continues to own exact-SHA application deployment only.
- **Retired `.env.production` and `docker-compose.prod.yml`.** The tracked
  templates were not used by Railway and no longer satisfied the production
  trust contract: they omitted signing material, migrations, exact build
  provenance, and the supported private-service posture. Production now has
  one documented source of truth: the repository Dockerfile deployed from an
  exact SHA with configuration and secrets held in Railway service variables.
- **Regression coverage keeps production-looking secret files out of the
  repository.** The retired paths and legacy Railway Config as Code filenames
  are ignored, the onboarding contract pins their absence, and focused guards
  require every tracked IaC variable to remain `preserve()`-only. The remaining
  Compose file is explicitly local-development-only and no longer advertises a
  commented production stack.

### 🔎 `permit verify` names missing action context, and the live loop proves it

- **`POST /v1/permits/verify` asked without `wallet_id` or `tool` no longer
  answers `permit_wallet_mismatch`.** The endpoint decides an action, so it
  evaluated the absent fields as empty strings and landed on a binding reason
  that reads as "this permit is not yours" — to the permit's own subject. It
  now answers `permit_verify_context_missing` with `details.missing` naming the
  fields that were left out. Reasons that do not depend on the missing context
  (`permit_not_found`, `permit_expired`, `permit_revoked`) are unchanged, as is
  the 403 that keeps an unrelated caller from reading a permit by id.
- **`scripts/live_loop_proof.py` now covers permit verification.** The run adds
  a `verify` stage before the invoke (the granted action must verify
  `valid: true`) and a `verify-scope` check before the denial (the same
  endpoint must refuse a *registered* tool the permit does not name, with
  `permit_tool_not_allowed`). An unregistered tool name proves nothing here:
  "no such tool" is not "your permit does not cover it".

### 🔒 Production refuses a SQLite `DATABASE_URL` at boot

- **The premise behind eleven of the twelve audit findings no longer holds.**
  Those findings were live because `SELECT ... FOR UPDATE` is a silent no-op on
  SQLite and nothing refused SQLite in production. `validate_trust_mode_config`
  now refuses a SQLite `DATABASE_URL` — file *and* in-memory spellings — in
  production-like environments, and refuses an empty one, since wallets,
  permits, receipts, and the ledger are relational and `get_engine()` returns
  `None` without it.
- This is a **separate control** from the `STATE_BACKEND` guard added in #304.
  That one governs the key/value durable-state store; this one governs the ORM
  engine the money and permit paths actually write through. The gap between
  them was reachable: `STATE_BACKEND=redis` with a `REDIS_URL` satisfies the
  state check completely while `DATABASE_URL` stays SQLite, which is precisely
  the posture `tests/test_trust_mode_guardrails.py::test_a_redis_state_backend_does_not_excuse_a_sqlite_database_url`
  now pins.
- Local development is untouched: SQLite remains the standard value outside
  production-like environments, and a regression test asserts it stays
  accepted there.

### 🔒 A dry-run session no longer confirms another tenant's session exists

- **`403` where a `404` was due.** Every `/v1/billing/dry-run/session`
  endpoint looked the session up first and checked wallet access second, so a
  caller holding any valid wallet-scoped key got `404` for an invented session
  id and `403` for a real one — enough to tell them apart with no access at
  all. The `403` body also carried the session's *owning* `wallet_id`,
  disclosing another tenant's wallet id outright.
- A session the caller may not see now answers exactly as one that does not
  exist, on all five endpoints that accept a session id (`GET`, `DELETE`,
  `commit`, `revert`, and `dry-run/charge`). Authorized callers are
  unaffected — a regression test pins that the owner still reads its own
  session.
- Session ids are UUID4 and cannot be enumerated, so exploiting this needed an
  id learned elsewhere (a log, a trace, a shared URL).

### 🧾 Metering and velocity hardening

- **A rejected charge no longer decrements a velocity period it never
  contributed to.** The hourly and daily counters roll over independently, and
  a rollover between the increment and its reversal left the reversal taking
  credits off the *new* period's total. Each counter is now reversed under the
  period marker it was recorded against, separately, so a rolled daily window
  cannot suppress an hourly reversal that is still owed. The direction is the
  point: an over-count throttles a caller who did not spend and heals at the
  next rollover, while an under-count silently raises the effective spend cap
  and delays the anomaly auto-freeze.
- **`/v1/billing/charge` answers 404 for an unknown wallet** instead of letting
  `WalletNotFoundError` escape as a 500 — the six other endpoints in that
  router already did.
- **Negative and zero `units` are refused at the billing engine.** A negative
  `units` made `charge_amount` negative, and the guarded debit then read
  `balance >= charge_amount` as trivially true and applied
  `balance - charge_amount` — *raising* the balance. Reproduced against the
  unfixed engine: a wallet at 100 charged `units=-5` ended at 110, with a
  ledger entry recording `action="debit", amount=+10`, so the audit trail
  agreed it was a charge. The router refused it through `gt=0`; the governed
  MCP path and the SDK do not pass through the router.
- **The dry-run endpoint validates `units` too.** `POST /v1/billing/dry-run/charge`
  has two branches: with a session id it calls `ShadowLedger.simulate_charge`
  directly and never reaches `BillingEngine.charge`, so the engine guard did
  not cover it; without one it reached the engine and the guard escaped as a
  500. `SimulatedChargeRequest.units` now carries the same `gt=0` and
  `allow_inf_nan=False` constraints as the real charge, refusing both branches
  with a 422 before either is chosen.
- **Non-finite `units` are refused**, at the query boundary
  (`allow_inf_nan=False`) and again in `BillingEngine.charge`, which the
  governed MCP path and the SDK reach without passing the router. `gt=0` does
  not exclude an infinite float, and one reaching a write would put a
  non-finite amount in the ledger that no reconciliation can remove.
- **Four guarded writes from the previous release gained the regression tests
  they shipped without**: the `refund_charge` credit, `_apply_refund`, the
  operator refund's permit release, and the Stripe fiat clawback. Each was
  confirmed to fail against the read-modify-write it replaced.
- Tests that force a concurrent writer into an open transaction are now skipped
  when `DATABASE_URL` names a real-locking engine. They depend on the lock
  being a no-op; against a real one they would hang rather than fail.

### 🔌 Standard `/mcp` endpoint now served by the official MCP SDK

- **The opt-in `POST /mcp` endpoint no longer hand-rolls JSON-RPC.** The
  official MCP python SDK's stateless Streamable HTTP transport (JSON-response
  mode, one fresh transport per request) now owns the entire protocol
  surface: `initialize` and protocol-version negotiation (through
  `2025-11-25`), notifications, `ping`, JSON-RPC framing, parse errors,
  Accept/Content-Type validation, and error envelopes.
- The trust plane is unchanged and stays this codebase's only contribution to
  the endpoint: API-key/JWT auth and origin validation at the HTTP layer, and
  a `tools/call` handler that mints the bounded single-tool permit and runs
  the same governed permit → meter → exactly-once dispatch → signed receipt
  pipeline, preserving the JSON-RPC governance error codes (`-32001`,
  `-32003`, `-32004`, `-32005`) and receipt-bearing error `data`.
- Signed receipts now also ride the spec's extension point —
  `result._meta["io.agentmiddleware/receipt"]` — alongside the existing
  top-level `receipt` field, so standards-compliant clients that strip
  unknown result fields still get the receipt.
- Added an external end-to-end proof (`tests/test_minimal_path_e2e.py`): a
  real uvicorn process in strict trust mode, driven over HTTP by the official
  MCP SDK client, proving one governed tool call is authorized by a
  server-minted permit, charged exactly once for an idempotency key, replay
  answered with the original receipt, and the receipt verifiable via
  `/v1/receipts/verify`.

### 🌐 Public product direction

- Canonical public origins are `https://www.thisisatest.tech/` for the
  buyer-first marketing site and `https://api.thisisatest.tech` for API and
  machine discovery.
- Public product naming is **Agent Middleware API**. Contact metadata is omitted
  until an accountable display name and monitored address are configured.
- The broad production-beta roadmap and launch-thread draft are explicitly
  superseded by a one-tool design-partner pilot.
- Added a buyer-first, contact-gated marketing build with canonical metadata,
  robots/sitemap, favicon, social preview, and non-PII funnel analytics.
- Published one self-issued live `partner.echo` portable receipt plus its
  public-key snapshot and CI-covered offline tamper checks. The proof is
  explicitly not customer traction or independent key-identity attestation.
- Replaced the fabricated dashboard telemetry and parse-only verifier with a
  truthful public status/evidence index that never requests browser API keys.
- Added exact build commit metadata to both health endpoints and labeled
  process-local call counters separately from durable dispatch history.
- Documented the supported enterprise pilot boundary: one vendor-managed
  Railway project and dedicated API, PostgreSQL, Redis, origin, signing key,
  and administrator set per low-sensitivity design partner. Shared SaaS,
  customer-VPC/BYOC, and regulated production data remain out of scope.

### 🔬 Competitive research, and the positioning correction it forced

- **The interop question now has running code.**
  `examples/acta_receipt_interop.py` (plus `tests/test_acta_receipt_interop.py`,
  8 tests) transcodes a signed portable receipt into the ScopeBlind ACTA
  receipt envelope as a custom `agentmiddleware:governed_invoke` type — inner
  production signature verified over the exact `signing_input` bytes, outer
  Ed25519-over-JCS envelope, economic linkage as first-class fields, floats
  and unverified or linkage-less bundles refused. Deliberately an experiment
  in `examples/`, not a product surface; shipping it remains a product call.
- **The demand question now has an instrument.**
  `docs/partner-interview-script.md`: a past-tense-only discovery script with
  an incident-first structure, a commitment test priced in engineer-afternoons
  rather than opinions, a per-call scoring table, and a decision rule
  committed before the interviews so five calls produce a verdict.

- **Second research pass (2026-08-15) answered two of the open questions.**
  The protect-mcp receipt draft
  (`draft-farley-acta-signed-receipts`) was read directly: it is an individual
  submission with no IETF standing, its -02 revision adds a
  `spending_authority` receipt type (the closest competitor is standardizing
  *spend* evidence, though still nothing binding a debit to an idempotency
  record), and its namespaced types plus Merkle commitment mode make emitting
  our receipts in its envelope structurally cheap — interop is now a costed
  option rather than an unknown. Problem evidence was upgraded from one
  reproduction to a **confirmed production incident** of silent retry
  re-execution (`langchain-ai/langgraph#7417`, LangGraph Cloud, "2–3x
  redundant work and cost"), a second framework with the same documented gap
  (`crewAIInc/crewAI#5802`), and a first-hand practitioner report of one
  request producing four sends — while still recording that no duplicated
  *payment charge* in production is publicly confirmed, and that none of this
  is willingness-to-pay evidence. See `docs/market-research-2026-08.md` §8.

- Added `docs/market-research-2026-08.md`: MCP-native competitive set, market
  sizing, and problem evidence, each row carrying an explicit verification
  level. `stripe/ai#402` — a third-party issue report, with a reproduction, of
  agent-level retries creating duplicate charges — was read directly and is now
  the strongest external evidence for the wedge. It is a reported reproduction,
  not a confirmed production incident, and is labeled as such.
- **Signed, offline-verifiable receipts are no longer differentiating**, and the
  docs now say so. At least one MCP policy proxy ships Ed25519 receipts
  verifiable without calling its issuer, with an IETF Internet-Draft for the
  format. `WEDGE.md` and `ELEVATOR_PITCH.md` now lead with the economic claim
  instead: one accepted idempotency key, one dispatch, one ledger debit, one
  receipt, in a single persisted chain.
- `COMPETITIVE_ANALYSIS.md` gained a scope note and §9. Its "no competitor
  offers this" statements were true against Stripe/AWS/Okta and are false
  against the MCP-native set; both facts are now recorded rather than edited
  away.
- Added two prohibitions to `WEDGE.md`'s never-claim list: uniqueness
  superlatives, and compliance mapping to any named framework.
- Added `/compare/` to the marketing site — a named comparison including the
  rows this product loses, a build-vs-buy section against in-process
  reliability libraries, explicit fit/poor-fit criteria, and FAQ answers on
  compliance and the absence of pricing. A test asserts the page keeps naming
  alternatives, keeps conceding ground, and never acquires a superlative or a
  compliance guarantee. Static asset cache token bumped to `v=gateway-3`.

### 🧾 Denials an agent can act on, and trust reads a wallet can do itself

- **Permit denials now carry `details`** — the evaluated constraint and its
  numbers: `required_credits`/`remaining_credits` on a budget denial,
  `limit`/`calls_made` on a call-cap denial, `requested_tool`/`allowed_tools`,
  `missing_scopes`, `expired_at`, and so on. Surfaced on both governed
  transports (`detail.details` and JSON-RPC `error.data.details`), on
  `POST /v1/permits/verify`, on governed AWI actions, and as `denial_details`
  in the signed audit metadata. New terminal denial receipts also sign an
  optional stable `reason_code`, while richer details remain adjacent API and
  audit context and legacy receipts remain valid. See
  [`docs/denial-details.md`](docs/denial-details.md).
- **Offline verification now displays signed denial reasons.** Portable
  receipt exports include `reason_code` in `signing_input` only when present;
  successful and legacy receipts omit it. `b2a-verify-receipt` prints the
  verified reason without trusting an unsigned response field.
- **Binding mismatches stay silent about values.** `permit_wallet_mismatch` and
  `permit_key_mismatch` report only which binding failed — a caller that has
  not proved it is the subject learns nothing about the wallet or key the
  permit belongs to. Forbidden-field denials echo the field name, never its
  value.
- **Trust reads that required an operator key are now wallet self-service**,
  scoped to the caller: `GET /v1/permits` with no `wallet_id`,
  `GET /v1/audit/events` (including `summary=true`), `GET /v1/audit/summary`,
  `POST /v1/audit/verify-chain` with no wallet, and
  `GET /v1/receipts/reconciliation/refunds`. Naming another wallet is still
  refused, operator keys still get the cross-tenant view, and the refund
  **retry** stays operator-only because it moves money.

### 🔭 Self views for the two new front-door steps, and the positioning to match

- **Added `GET /v1/me/permit-requests` and `GET /v1/me/quotes`** — the calling
  wallet's own outstanding asks and unspent price commitments, alongside the
  existing `/v1/me/permits`, `/v1/me/receipts`, and `/v1/me/audit/events`.
  Listing permit requests is strictly read-only: it never advances a decision,
  so an agent can survey what it is waiting on without paging a human or
  minting a permit as a side effect of looking. `/v1/me/quotes?status=active`
  lists the spendable ones, and an unspent quote past its window reads as
  `expired` here exactly as the invoke path would treat it.
- **Positioning updated to cover the front door** — `WEDGE.md` (the ask/price
  steps, what they prove, and what not to claim about them), `README.md`
  (implemented table, API surfaces, docs index, governed call shape),
  `ELEVATOR_PITCH.md`, and the landing copy in `site/`.
- The permit-request API projection moved into the service layer so the poll
  endpoint and the wallet's own view report a request identically.

### 💵 Signed quotes — a price an agent can rely on

- **Added `POST /v1/quotes` and `GET /v1/quotes/{id}`** (`app/routers/quotes.py`):
  an agent asks what one call of a tool costs and gets a signed statement of
  the price, valid for `QUOTE_TTL_SECONDS` (default 600). Backed by the new
  `quotes` table (migration `031_quotes`). See
  [`docs/signed-quotes.md`](docs/signed-quotes.md).
- **The quote locks the price.** Passing `mcpContext.quote_id` on a governed
  invoke charges the quoted credits even if the tool's registered price has
  moved since — in either direction. The permit budget is checked against the
  quoted price too, so the permit sees what will actually be charged.
- **Single use.** A quote is spent by an atomic `active → consumed` UPDATE that
  also requires the window to still be open, so concurrent invokes cannot both
  ride one quote. An invoke that consumed a quote but could not charge returns
  it to `active`.
- **Invalid quotes deny rather than silently reprice** — `quote_expired`,
  `quote_already_consumed`, `quote_wallet_mismatch`, `quote_tool_mismatch`,
  `quote_not_found`. Substituting a different number is the one outcome a price
  lock must never produce.
- **Verifiable offline.** The signature covers the wallet, tool, credits, and
  window under the same Ed25519 key as permits and receipts, and is pinned to
  the `active` commitment so spending a quote does not invalidate the proof of
  what was promised.
- Tool pricing moved to `app/services/pricing.py` so the quote endpoint and the
  governed invoke that honors the quote compute from one definition.

### 🙋 Permit requests — an agent can ask a human for authority

- **Added `POST /v1/permit-requests` and `GET /v1/permit-requests/{id}`**
  (`app/routers/permit_requests.py`): an agent states the scope, budget,
  expiry, and justification it needs; a human is paged through Sentinel; the
  middleware mints the signed permit on approval and the agent polls until it
  appears. Backed by the new `permit_requests` table (migration
  `030_permit_requests`). See [`docs/permit-requests.md`](docs/permit-requests.md).
- **The decision binds to the reviewed terms.** Requested scopes, tools,
  budget, and expiry are frozen on the row and hashed; the mint reads that row,
  never the polling request, so an approved request cannot be re-aimed. Reusing
  an `Idempotency-Key` with different terms is a `409`, not a second page.
- **Minting happens exactly once.** The `pending → minting` transition is a
  conditional UPDATE, and the permit id is reserved when the human is paged —
  so a mint retried after a crash adopts the existing permit instead of issuing
  a second one carrying the same authority.
- **Expiry is enforced locally** (Sentinel keeps timed-out approvals "pending"
  forever), and the fail-closed rules match the invoke gate: simulated
  approvals never mint production authority, real mode without Sentinel config
  refuses, and a Sentinel outage returns a retryable `503` having minted
  nothing.
- **Added the approver card** (`app/services/approval_card.py`): scope, budget,
  and justification rendered from one template into both the notification email
  and a hosted page at `GET /v1/permit-requests/{id}/card`, so the two surfaces
  cannot show different terms for one decision. Read-only — approve/reject
  stays in Sentinel.

### 🔌 Standard MCP endpoint (opt-in)

- **Added `POST /mcp`** (`app/routers/mcp_standard.py`): a spec-compliant
  stateless Streamable HTTP surface for standard MCP clients — `initialize`
  with protocol-version negotiation, notifications (202), `ping`,
  `tools/list`, and `tools/call`. JSON responses only; no SSE stream, no
  sessions, so GET/DELETE answer 405. Cross-origin browser calls are
  rejected; batch requests are refused per the 2025-06-18 revision.
- **Server-minted permits keep the trust loop intact.** Standard clients
  cannot supply wallet/permit context, so `tools/call` mints a bounded,
  signed, single-tool, short-lived permit from the caller's wallet
  (`STANDARD_MCP_PERMIT_TTL_SECONDS`, default 120s) and delegates to the
  same governed invoke path as `/mcp/messages` — metering, receipts, and
  audit unchanged. Bootstrap/admin keys are refused (`-32003`): no wallet,
  no call. A client `Idempotency-Key` reuses the same auto-minted permit on
  retry, so governed replay returns the original receipt without a second
  charge.
- **Disabled by default.** `ENABLE_STANDARD_MCP_ENDPOINT=false` returns 404,
  so the surface cannot be advertised — or pass the MCP registry publish
  preflight — before an operator deliberately enables it.

### 📖 Failure semantics as a first-class spec

- **Added [docs/failure-semantics.md](docs/failure-semantics.md).** The
  complete contract for a metered call that dies mid-flight: all seven signed
  terminal outcomes (`success`, `denied`, `insufficient_funds`,
  `failed_refunded`, `delivery_uncertain`, `response_rejected`,
  `failed_unrefunded`), the crash windows the reconciler finalizes (after
  debit, after dispatch, after response, lost commit acks, effect-free), the
  replay contract, exactly-once refunds, and — deliberately — the list of
  things the system does not claim. Every behavioral row names the test that
  asserts it; all 31 cited tests exist and run in CI.
- **Crash-recovered receipts now sign byte-identical permit constraints.**
  The live invoke path normalized `aggregate_value_cap`
  (`Decimal("10.50")` → `"10.5"`) while the reconciler used `str(...)`, so a
  receipt minted during crash recovery could hash a different
  `constraints_evaluated` than a live receipt for the same permit. Both paths
  now delegate to a single `permit_constraints_snapshot` in
  `app/services/permits.py`, with a parity regression test.
- **Closed the one untested terminal outcome.** No test asserted a receipt
  with `outcome="insufficient_funds"`; `tests/test_mcp_trust.py` now proves a
  balance shortfall signs that receipt at 402/`-32004`, executes nothing,
  debits nothing, releases the reserved budget, and replays identically.
- **`delivery_uncertain` is now proved by a real process kill, not only by
  seeded state.** The two-process PostgreSQL harness previously exercised the
  local execution path only: its stress tool was registered with
  `register_local`, its control endpoint never called the dispatch reconciler,
  and so no `mcp_dispatch_attempts` row — and no `delivery_uncertain` — was
  ever produced by an actual crash. The remote state machine's crash behavior
  was covered only by in-process tests that seed durable states through the
  production service API. The harness now also registers an upstream-backed
  tool and gates the two boundaries that matter: `after_mark_dispatched` (past
  the durable checkpoint, before any effect) and `after_upstream_effect` (the
  effect landed, the acknowledgement did not). Killing a worker at either one
  and reconciling proves the attempt terminalizes to `delivery_uncertain`, the
  charge and permit reservation are retained with no refund, the upstream
  side-effect count never grows, a client retry replays the ambiguity instead
  of re-executing, a second sweep is a no-op, and the recovered receipt's full
  evidence bundle verifies.
- The upstream effects table permits duplicate call tokens deliberately, so a
  redispatch after ambiguity would surface as a second row rather than being
  hidden by a unique constraint.
- **Every instrumented crash boundary is now exercised.** The harness
  instruments twelve fault points; six scenarios reached five of them and the
  proof matrix recorded the other seven as a known gap. A table-driven boundary
  suite now kills a worker at each of the seven and pins the disposition it must
  leave, so `prove-crash-recovery` runs thirteen scenarios and the gap is
  closed. Each expectation was checked against the implementing code before
  being asserted, rather than recorded from observed behaviour.
- **Two conservative behaviours were documented more broadly than they are
  implemented, and the docs now say so.** `failure-semantics.md` window E
  claimed an effect-free crash releases the idempotency key for retry; that
  sweep is scoped to `operation_kind == "upstream_mcp"`, so a local-path crash
  in the same window is held in progress and the key cannot be reused without
  an operator. A new window F records the matching budget case: a reservation
  stranded before any charge stays on a live permit — reclaiming it early could
  let a concurrent request over-spend — and is released only when the permit is
  revoked or expires. Both are correct fail-closed choices; neither was
  written down.
- **The pre-checkpoint window is proved by kill too.** A third scenario gates
  `after_debit_commit` on the remote path, killing the worker while the attempt
  is still `prepared` and has not yet been told which ledger entry paid for it.
  Recovery must locate the orphaned debit by its operation identity rather than
  by the attempt's null pointer, refund it exactly once, release the
  reservation, sign `failed_refunded`, and never contact the upstream server.
  This is the counterpart to the ambiguous cases: a crash *before* the
  checkpoint is provably non-delivered, so it resolves in the caller's favour
  rather than being retained.

### 🔍 Observability

- **`/health/dependencies` now reports `environment` and `production_like`.**
  Whether the production trust guardrails engage depends entirely on
  `ENVIRONMENT`, which defaults to `"local"` — but no endpoint exposed the
  resolved value, so the only way to audit a running host was to read its
  secret store. A deploy that never sets the variable runs with those
  guardrails silently disabled; both fields are non-secret and make that
  externally verifiable. Additive: no existing field changed.

### 🔒 Security

- **Unclassified failures on the MCP surface no longer echo the exception.**
  The catch-all branches on `POST /mcp/messages`, `POST /mcp` and
  `POST /mcp/tools/{service_id}/invoke` returned `str(exc)` as the error
  message; for a database driver failure that is the SQL statement itself
  (the adversarial pass on #396 reproduced a `-32603` carrying the wallet
  `SELECT`). Each route now answers `internal_error` with a `correlation_id`
  in `data` (the legacy HTTP route carries it in `structuredContent`) and
  logs the real exception under that id. On `POST /mcp` the boundary sits in
  the SDK tool handler itself, so a failure in the registry lookup, the
  wallet-policy read, or the auto-permit mint is sanitized too; the SDK would
  otherwise answer any escaping exception as `str(err)`. Every message a
  client matches — `insufficient_funds`, `wallet_frozen`,
  `idempotency_key_reused`, `Tool not found…`, the tool's own error on a
  failed call — is unchanged; the `ValueError` classifier is now explicit
  about which texts are contract and treats the rest as unclassified. One
  legacy message does change: an unpermitted call whose tool failed *and*
  whose refund then failed used to return the composed
  `tool_error:…;refund_failed:…` text; that is a refund-store failure, so it
  is now `internal_error` on the wire, with the composed reason kept in the
  audit event. The governed counterpart (the `failed_unrefunded` receipt)
  likewise drops the refund store's text from its message, replayed envelope
  and receipt reason: it is now `refund_failed; tool_error:…`, the shape the
  upstream-dispatch path already used, and the full diagnostic stays in the
  server log and the linked audit event.
- **The child-wallet lifetime spend cap is enforced by the database.**
  `lifetime_debits + charge_amount <= max_spend` was checked against an earlier
  read while the increment happened later, so concurrent charges could push a
  delegated wallet past the ceiling its parent granted. The cap now travels
  with the debit as its own predicate. (Raised by review on #305 — the balance
  guard and the cap are separate predicates, and fixing one did not carry the
  other.)
- **Every wallet money move is now decided by the database too.** The same
  read-modify-write shape as the permit fixes below, in the paths that hold
  actual credits. All were serialized only by `SELECT ... FOR UPDATE`, a
  silent no-op on SQLite:
  - `charge` read the balance, checked it, and several statements later wrote
    back `balance - amount` computed from that read. A charge committing in
    between was **overwritten**: the ledger recorded the debit but the balance
    never reflected it, so that request was served for free and the books
    stopped balancing. The debit is now one guarded UPDATE that repeats
    `balance >= amount` as its own predicate.
  - `reclaim_child_wallet` read the child's balance, zeroed the child, and
    credited the parent by the amount it had read. Two concurrent reclaims
    each credited the parent in full — **minting credits that never existed**.
    The child's balance is now claimed by a guarded UPDATE before any of it
    reaches the parent.
  - Refund credits (`refund_charge`, and the operator repair in
    `refund_reconciliation`) wrote absolute totals, so one of two concurrent
    refunds was lost outright — the customer's money.
  - The velocity counters `hourly_spent` / `daily_spent` accumulated by
    read-modify-write. Under-counting there does not skew a metric; it is what
    the spend cap and the anomaly auto-freeze are measured against, so **both
    controls silently stopped firing** exactly when spend was most concurrent.
  - The Stripe cumulative-refund clawback wrote a balance derived from an
    earlier read, against fiat Stripe had already returned.
  - `refund_reconciliation` also mutated `permit.spent_credits` directly,
    outside the module that guarantees every such write is guarded. That
    guarantee is only as good as its weakest caller.
  - New `app/db/sql_expressions.py` holds the shared clamped-decrement
    expression, so the safe form is defined once rather than re-derived.
- **Every permit budget write is now decided by the database, not by a value
  this process read earlier.** Three paths in `permits.py` wrote
  `spent_credits` from a stale read, serialized only by `SELECT ... FOR
  UPDATE` — which is a silent no-op on SQLite, and nothing in this repository
  forbids SQLite in production. All three are fixed, and each ships a
  regression test confirmed to fail against the unfixed source:
  - `reserve_budget` gated on `status` and the cap but **not on expiry**, so a
    permit past its `expires_at` kept funding work until some other process
    happened to flip its status — authority outliving its own deadline. The
    expiry is now in the statement's predicate.
  - `reserve_budget` also collapsed every guarded-write failure to
    `permit_budget_exceeded`, telling an operator to top up a permit that had
    actually been revoked or had expired. It now classifies status, then
    expiry, then budget, matching `authorize_and_reserve`.
  - `release_dispatch_budget_once` decided whether it had already run by
    reading `budget_released_at` and then writing it. Two callers both saw
    `NULL`, both passed, and the reservation was released **twice**, leaving
    the permit under-spent and able to exceed its own cap. The checkpoint is
    now claimed by a guarded UPDATE before any budget moves.
  - `reconcile_budgets` recomputed an absolute total from receipts and wrote
    it back unconditionally, erasing any reservation that landed mid-pass. It
    now commits only where the stored spend still equals what that pass read,
    and skips rather than clobbering — optimistic concurrency control, with
    the permit re-examined on the next pass.
- **The governed AWI HTTP charge is now keyed to its idempotency record.**
  `awi_http_governance.py` called `money.charge()` with no `operation_key`, so
  the debit had neither the `uq_ledger_wallet_operation_key` constraint nor the
  adopt-the-existing-debit recovery the governed MCP path relies on. If the
  charge committed but its acknowledgement was lost, the handler released the
  permit budget and *completed* the idempotency record as `charge_failed`; the
  caller's key then replayed a permanent error, so a retry under a fresh key
  was **debited a second time for one logical action**, and because
  `response_json` was non-NULL neither reconciler branch ever flagged the
  orphan. Six governed endpoints route through this path. Unlike the
  read-modify-write races elsewhere in this codebase, this one did not depend
  on a row lock being a no-op — it was exposed on PostgreSQL too.
- **The public MCP `verify_receipt` tool no longer describes a caught forgery
  as a verifier limitation.** It reports `MISMATCH` before consulting
  `is_tampered`, so a bundle whose envelope disagrees with its signed content
  is not narrated to the model as a bad signature — or, previously, as
  "CANNOT VERIFY (unsupported)". See `b2a_sdk/CHANGELOG.md` for the verifier
  change this depends on.
- **`.env.production` now sets `ENVIRONMENT=production`.** It omitted the
  variable entirely, so `Settings.ENVIRONMENT` fell back to its `"local"`
  default and `is_production_like_environment()` returned `False` — meaning a
  host deployed from the file named `.env.production` ran with *every*
  production trust guardrail silently disabled.

### 📝 Documentation honesty

An audit of the documented setup paths found 26 confirmed defects. The README
was already accurate; almost everything else was not.

- **Removed `pip install` commands for packages that are not published.**
  `agent-middleware-api`, `agent-middleware-awi`, `langchain-agent-middleware`,
  `crewai-agent-middleware`, and `autogen-agent-middleware` are all absent from
  PyPI, yet were documented as plain installs across the four
  `framework_integrations/README.*` files, the three `wrappers/*/README.md`
  files, `docs/awi-adoption-guide.md`, and two package docstrings. Each now
  documents the local path install that actually works. The wrapper
  instructions install `./b2a_sdk` first, without which the editable install
  fails to resolve its own `b2a-sdk>=0.3.0` dependency.
- **Fixed imports of a module that does not exist.** Every
  `framework_integrations` README documented `from agent_middleware import ...`;
  the importable module is `framework_integrations`.
- **Documented startup blocks now include the signing seed.**
  `docs/golden-path.md`, `DEMO_SCRIPT.md`, and `docs/demo-instance.md` each
  started the API without `TRUST_SIGNING_PRIVATE_KEY_B64`, so the server exited
  before binding a port and every subsequent step in those guides was
  unreachable. Each now generates the seed once and reuses it, because
  rebinding a `TRUST_SIGNING_KEY_ID` to new material against a persistent
  database is rejected with `signing_key_id_public_key_mismatch`.
- **Corrected SDK constructor keywords.** `docs/agent-recipes.md` and
  `docs/agentmarket-submission.md` passed `api_url=` and `wallet_id=`, both of
  which raise `TypeError`; the parameter is `base_url=` and there is no
  `wallet_id`. All five documented constructors are now verified to construct.
- **Fixed the runnable examples.** `examples/dry_run_example.py` and
  `examples/mcp_tool_example.py` inserted the repository root onto `sys.path`,
  which shadowed the real package (sources live in `b2a_sdk/src`) and made
  every run die at `ImportError: cannot import name 'B2AClient'`.
- **Marked the aspirational parts of `docs/awi-adoption-guide.md`.** `AWIAdapter`
  does not exist anywhere in the tree. AWI sections are now labelled
  `[implemented]` or `[not implemented]`, and the guide leads with the frozen
  proof-surface status. The one adapter that does exist, `AWIFallbackAdapter`,
  now shows its real import path.
- **`examples/dry_run_example.py` now runs to completion.** It created a sponsor
  wallet, then billed every operation against the hardcoded id `sponsor-0`,
  which never exists — the server assigns ids like `spn-bde42b5c4606`. Each
  dry-run call returned `404 wallet_not_found`. The example now uses the id it
  is given, and the `@billable` functions moved inside the demo because the
  decorator captures `wallet_id` at decoration time, before any wallet exists.
  Its docstring now records the real prerequisite: the dry-run endpoints are on
  the billing router, a proof surface, so the API must run with
  `ENABLE_PROOF_SURFACES=true`.
- **`docs/demo-instance.md` no longer points at a missing compose file.**
  `docker-compose.demo.yml` is not in the repository; the guide now says to save
  the inline YAML under that name first.
- **Corrected the `VALID_API_KEYS` comment in `.env.example`.** It promised that
  an empty value yields open/development mode. Open mode also requires
  `DEBUG=true`, and the file ships `DEBUG=false`, so an empty value actually
  fails closed with `403 invalid_api_key`.

### 🐛 Reliability & fixes

- **Added the missing `scripts/core_quality_gate.sh`.**
  `scripts/repo_guardian.py` has always invoked it, but the file did not exist,
  so the guardian's "core quality gate" check failed unconditionally on every
  run and inflated its failure count. It now runs the same `ruff` and `mypy`
  checks as CI's lint job.

### 🐛 Onboarding & developer experience

- **`.env.example` now produces a server that boots.** `TRUST_MODE_ENABLED`
  defaults to true and trust mode refuses to start without signing material, so
  `TRUST_SIGNING_PRIVATE_KEY_B64` is required in *every* environment — but it
  was documented only inside a commented-out block labelled "production
  checklist". Copying the file and starting the API died with
  `SigningKeyError: trust_signing_private_key_required`. The signing seed is now
  a required top-level key with the generation command inline. The durable-state
  defaults also moved from a placeholder PostgreSQL DSN (which failed with
  `socket.gaierror` under `ENVIRONMENT=local`) to the local SQLite path the
  README documents, with the PostgreSQL block kept as commented production
  guidance.
- **Failed startups now say how to fix themselves.** Signing-key validation
  failures log an actionable `remediation` field — including the exact seed
  generation command — next to the existing error code. The
  `trust_signing_private_key_required` /
  `invalid_trust_signing_private_key` codes are unchanged, so
  `/health/dependencies` consumers are unaffected.
- **Trust gate scripts no longer depend on a specific interpreter name.**
  `scripts/trust_coverage_gate.sh` and `scripts/trust_release_gate.sh` resolved
  `python3.12` by existence alone and fell back only to `python`, skipping
  `python3`. On any machine where a bare `python3.12` is on `PATH` without the
  project's dependencies, both gates failed with `No module named pytest`. They
  now share `scripts/lib/python_env.sh`, which selects the first interpreter
  that can actually import pytest and otherwise falls back to
  `uv run --with-requirements requirements.txt`, matching every other Makefile
  target. `PYTHON` and `PYTEST` overrides still work, and CI behaviour is
  unchanged.

## 1.2.0 deployment (untagged) - 2026-08-08

The Railway deployment reported application version `1.2.0`, but no final
`v1.2.0` tag was created. `f365b69` was part of the deployment history, not a
final release tag. These are the accumulated changes since v1.1.0; they will be
released together with subsequent public-product work as `v1.3.0` after the
exact release commit passes the full gate.

### 🔒 Security

- Removed a leaked production API key, added secret scanning, and hardened the
  live test harness (#201).
- API key rotation: runbook, generator/verifier tooling, and incident record
  (#202).
- Closed confirmed trust-plane authorization and isolation gaps (#203).
- Key revocation now contains compromises; negative-balance chargebacks are
  contained (#204).
- Removed plaintext owner keys and made owner-key retirement rolling-safe
  (#205); closed the refresh-token rollout window.
- **CORS: never pair credentialed responses with a wildcard origin** (#206).
  With `CORS_ORIGINS="*"` (the default) and `allow_credentials=True`, Starlette
  reflected the caller's `Origin` and still returned
  `Access-Control-Allow-Credentials: true`, allowing any website to make
  credentialed cross-origin reads against the trust plane. Credentials are now
  enabled only when `CORS_ORIGINS` is an explicit allowlist; a wildcard origin
  serves `Access-Control-Allow-Origin: *` with credentials disabled. Operators
  running a browser client on a separate origin must set `CORS_ORIGINS` to that
  origin's exact value. Added regression tests in `tests/test_cors_security.py`.

### 🛡️ Trust plane & governance

- Hardened governed MCP dispatch and the SDK; closed MCP transport and refund
  gaps.
- Trust-plane P0 integrity hardening; permit creation captures `subject_key_id`
  from the auth context.
- **Key rotation now revokes the old authority** (#207). Rotation previously
  left the superseded authority usable, so a rotation performed in response to a
  compromise did not actually contain it.
- **Frozen-wallet denial semantics preserved** (#208), keeping the distinct
  frozen error code rather than collapsing it into a generic denial.
- **Child-wallet TTL enforced across every governed spend path** (#209), with
  follow-up review gaps closed (#213).

### ✨ Features

- Human dashboard, observability endpoints, and accessibility tests.
- Budget percentage alerts and `/v1/me/alerts`.
- Opt-in `ENABLE_DOGFOOD_TOOL` for live `partner.notes.write`.
- Agent-discovery pointers on the marketing site, plus published agent discovery
  entrypoints (#210).

### 🌐 Site

- Canonicalized the legacy Vercel host (#211) and redirected the legacy Vercel
  root (#212).

### 🐛 Reliability & fixes

- Validate the signing key at startup and in health checks.
- Normalize tz-aware datetimes to naive UTC for PostgreSQL; keep migration
  revisions PostgreSQL-compatible.
- Fix sponsor-wallet ledger FK ordering; harden production migration boot.
- Discovery honesty: stop advertising unpublished SDK installs; gate MCP
  discovery behind the wedge.

### 📦 Dependencies

- Bumped `mcp`, `stripe`, `uvicorn`, and `redis` (Dependabot).

## [v1.0.0] - 2026-04-16

### 🚀 Historical broad-platform release

**This release completes the full Agentic Web Interface (AWI) vision from arXiv:2506.10953v1.**

#### Phase 9: AWI Phase 9 — Paper Gap Closure

- **Agentic Web Interface (AWI)** — Stateful sessions, semantic actions, progressive representations
- **Passkey Authentication** — FIDO2/WebAuthn for high-risk action verification (`/v1/awi/passkey/*`)
- **Bidirectional DOM Bridge** — Playwright-powered browser automation for real website interaction (`/v1/awi/dom/*`)
- **RAG Memory Engine** — Semantic search over session histories with ChromaDB persistence (`/v1/awi/rag/*`)
- **Agent Discoverability** — Full discovery surfaces: `/.well-known/agent.json`, `/v1/discover`, `/mcp/tools.json`, `/llm.txt`

#### Phase 9.1: Agent Discoverability Sprint

- All Phase 9 capabilities registered in MCP tool manifest (9 new tools)
- `/.well-known/agent.json` updated with Phase 9 capabilities
- `/llm.txt` documentation includes Phase 9 examples
- Root endpoint includes `awi_phase9` service definition

#### Phase 9.2: Playwright DOM Bridge

- **Real browser execution** — `page.click()`, `page.fill()`, `page.goto()`, etc.
- DOM extraction — forms, buttons, links, navigation from live pages
- Session lifecycle — proper page/context management
- AWISessionManager routing — actions automatically route to live browser when attached

#### Phase 9.3: WebAuthn Real Verification

- **py_webauthn integration** for production-ready cryptographic verification
- Signature verification against stored public key
- Authenticator counter checking (prevents cloned credentials)
- Challenge freshness and origin validation
- Credential registration API

#### Production Hardening

- **Auth fail-safe** — Rejects requests if `VALID_API_KEYS` unset in production
- **Background cleanup** — Periodic task cleans expired WebAuthn challenges and AWI sessions
- **ChromaDB RAG persistence** — Vector storage for semantic memory

#### All Phase 9 MCP Tools

| Tool | Credits | Description |
|------|----------|-------------|
| `awi_passkey_challenge` | 1 | Generate passkey challenge |
| `awi_passkey_verify` | 2 | Verify passkey response |
| `awi_dom_bridge_session` | 5 | Create browser session |
| `awi_dom_sync` | 3 | Execute action via DOM |
| `awi_dom_state` | 2 | Get DOM state representation |
| `awi_dom_action_preview` | 2 | Preview action translation |
| `awi_memory_index` | 5 | Index session for search |
| `awi_rag_query` | 3 | Semantic search |
| `awi_session_context` | 2 | Get session context |

**Tests:** 69 Phase 9 tests passing (339 total)

---

## [v0.3.0] - 2026-04-16

### ✨ Major Features — Agentic Web Interface (AWI)

**Implements arXiv:2506.10953v1 "Build the web for agents, not agents for the web"**

- Full **Agentic Web Interface** layer (stateful AWI sessions, higher-level actions, progressive representations)
- Standardized action vocabulary (13 high-level actions: `search_and_sort`, `add_to_cart`, etc.)
- Progressive information transfer engine (`awi_representation.py`)
- Agentic task queues with concurrency limits and safety controls
- Human-in-the-loop intervention (`/v1/awi/intervene`)
- Full integration with existing MCP proxy, Behavioral Sandbox, and `/v1/ai` intelligence layer
- Behavioral Sandbox Engine (Phase 6) for real tool execution in isolated environments

**Tests:** +22 new AWI tests (total 302 passing)

**Next:** Phase 8 — External AWI Adoption Kit for website owners.

---

## [v0.2.0] - 2026-04-16

### 🚀 Major Features

- **MCP Server Generator** — `@mcp_tool` decorator, unified ServiceRegistry, dynamic MCP proxy (`/.well-known/mcp/tools.json` + JSON-RPC), standalone CLI generator
- **Dry-Run Sandbox / Shadow Ledger** — Stateful Redis-backed cost simulation with `async with b2a.simulate_session() as sim:`
- **Stripe Identity KYC** — Human sponsor verification before fiat top-ups
- **API Key Rotation** — Automatic on velocity freeze + grace period + webhooks
- **Agent Intelligence Layer** — Full `/v1/ai` (decide/heal/query/memory/learn) with multi-provider support

### Additional Features

- PostgreSQL Ledger with ACID Transactions (`app/services/agent_money.py`)

- **PostgreSQL Ledger with ACID Transactions** (`app/services/agent_money.py`)
  - Complete rewrite replacing in-memory `WalletStore` with SQLModel + PostgreSQL
  - `SELECT ... FOR UPDATE` locking for atomic operations
  - Decimal precision for all monetary calculations

- **Stripe Fiat Ingestion** (`app/services/stripe_integration.py`)
  - `/top-up/prepare` endpoint generates PaymentIntent client secret
  - Stripe webhook handler with hybrid idempotency (DB UNIQUE constraint + IntegrityError catch)
  - Automatic credit allocation on successful payment

- **Stripe Identity KYC Verification** (`app/services/kyc_service.py`, `app/routers/kyc.py`)
  - `/v1/kyc/sessions` - Create Stripe Identity verification session
  - `/v1/kyc/status/{wallet_id}` - Check KYC verification status
  - `/v1/kyc/verifications/{verification_id}` - Get verification details
  - Sponsor wallets can require KYC before allowing fiat top-ups
  - Wallet status changes to "pending_kyc" until verification completes
  - Webhook handlers for Identity verification events
  - KYC verification status enforced on top-up preparation
  - Email/Slack notifications for KYC approval/rejection

- **Agent Notifications** (`app/services/notifications.py`)
  - Email alerts via Resend API
  - Slack webhook notifications
  - Velocity freeze/unfreeze alerts

- **Agent-to-Agent Transfers** (`app/routers/billing.py`, `app/services/agent_money.py`)
  - `/transfer` endpoint for atomic credit transfers between wallets
  - Child wallet creation with spend limits and TTL
  - Swarm budget aggregation

- **Service Marketplace** (`app/services/agent_money.py`, `app/schemas/billing.py`)
  - Service registry for agent-to-agent service offerings
  - `/services` endpoints for registration and discovery
  - Service invocation with automatic credit transfer

- **Spend Velocity Monitoring** (`app/services/velocity_monitor.py`)
  - Per-wallet hourly/daily spend tracking
  - Anomaly detection using rolling average and standard deviation
  - Auto-freeze on velocity threshold breach
  - `/wallets/{wallet_id}/velocity` status endpoint

- **Webhook Router** (`app/routers/webhooks.py`)
  - `POST /webhooks/stripe` - Stripe event handler
  - `POST /webhooks/stripe/test` - Test webhook connectivity
  - `POST /webhooks/stripe/identity` - Stripe Identity webhook handler

- **Python SDK** (`b2a_sdk/`)
  - `B2AClient` async HTTP client for agent integration
  - `@monitored` decorator for usage tracking
  - `@billable` decorator for automatic credit deduction
  - `@combined` decorator for chained operations
  - Full type hints and documentation

- **MCP Server Generator** (`app/services/service_registry.py`, `app/services/mcp_generator.py`, `app/routers/mcp.py`)
  - Unified service registry for local (SDK) + persistent (DB) services
  - `@mcp_tool` decorator for auto-registering Python functions as MCP tools
  - Dynamic MCP proxy: `/.well-known/mcp/tools.json`, `/mcp/messages` JSON-RPC
  - Standalone server generator: `python -m b2a_sdk.mcp standalone --output server.py`
  - CLI tools: `generate`, `list`, `serve`, `standalone` subcommands
  - Pydantic to MCP JSON Schema conversion

- **Dry-Run Sandbox** (`app/services/shadow_ledger.py`, `b2a_sdk/`)
  - Redis-backed shadow ledger with 15-minute TTL sessions
  - Stateful cumulative simulation (balance tracking across charges)
  - `async with b2a.simulate_session()` context manager
  - `b2a.get_dry_run_estimate()` for single-shot cost checks
  - Velocity isolation: dry runs never touch VelocityMonitor

- **API Key Rotation** (`app/services/api_key_service.py`, `app/routers/api_keys.py`)
  - `POST /v1/api-keys` - Create new API key for wallet
  - `GET /v1/api-keys/{wallet_id}` - List all keys for wallet
  - `POST /v1/api-keys/rotate` - Rotate key with optional revocation
  - `DELETE /v1/api-keys/{wallet_id}/{key_id}` - Revoke specific key
  - `POST /v1/api-keys/emergency-revoke` - Emergency revocation for compromised wallets
  - `GET /v1/api-keys/{wallet_id}/logs` - Rotation audit logs
  - Keys stored hashed (SHA-256) with masked display
  - Automatic rotation on suspicious activity
  - Security alerts via Slack notifications

- **Sandbox Engine Wired to Billing** (`app/services/shadow_ledger.py`, `app/routers/billing.py`)
  - `POST /v1/billing/dry-run/session/{session_id}/commit` - Commit sandbox to real billing
  - `POST /v1/billing/dry-run/session/{session_id}/revert` - Revert and discard sandbox
  - Simulate operations in sandbox, then commit to apply charges
  - Revert to cancel without affecting real wallet
  - Full audit trail of committed vs reverted operations

- **Database Migrations** (`migrations/versions/`)
  - `001_initial.py` - Core wallet/ledger schema
  - `002_stripe_fields.py` - Stripe payment tracking fields
  - `003_velocity_monitoring.py` - Velocity monitoring fields
  - `004_kyc_verification.py` - KYC verification tables
  - `005_api_keys.py` - API key rotation tables

### Changed

- **`app/core/config.py`** - Added Stripe, notification, velocity monitoring, and KYC settings
- **`app/main.py`** - Added KYC and API key routers
- **`app/schemas/billing.py`** - Added KYCStatus, APIKeyStatus, RotationType, and sandbox schemas
- **`app/db/models.py`** - Added KYCVerificationModel, APIKeyModel, KeyRotationLogModel
- **`app/db/converters.py`** - Added kyc_status to wallet conversion
- **`app/services/shadow_ledger.py`** - Added commit_session and revert_session methods
- **`app/routers/billing.py`** - Added commit/revert endpoints for sandbox sessions
- **`tests/conftest.py`** - Added cleanup for API key tables

### Fixed

- Decimal serialization in Pydantic schemas (use float for API compatibility)
- Offset-naive vs offset-aware datetime handling in velocity monitor
- Child wallet `owner_key` made nullable (child wallets don't have owners)

### Dependencies

- Added `stripe>=6.0.0` for payment processing
- Added `mcp>=1.0.0` for MCP Server SDK (optional)
