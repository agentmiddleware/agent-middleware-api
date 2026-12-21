# AMW feature map

The shared vocabulary for Agent Middleware (AMW) behavior, from the API
caller's point of view. When a human or an agent says one of the names in
the left column, this is the feature they mean, the endpoints that expose
it, where it lives in the code, and the invariant that must hold. Derived
from the code on `main` (routers mounted by `app/main.py`, the checked-in
OpenAPI surface in `docs/openapi.json` — 73 paths — and the services under
`app/services/` and `app/trust/`). If this map and the code disagree, the
code wins and this map is the bug.

## The canonical loop

The repo's own statement of the loop (`AGENTS.md`) is:

```text
discover → authenticate → authorize → invoke → meter → receipt → audit → govern
```

The README compresses the caller-visible core to `permit → execute →
receipt`. Spelled out with the states a caller can observe:

1. **Discover** the tools and the gateway's trust keys.
2. **Authenticate** with an API key (`X-API-Key` header).
3. **Authorize**: get a quote (optional), then a **permit** — a scoped,
   signed statement of which tools the agent may call, what it may spend,
   and until when.
4. **Invoke** the governed MCP path with a permit and an idempotency key.
   The gateway claims the dispatch (the dispatch fence) and debits the
   wallet as one governed operation.
5. The outcome is either a **confirmed outcome** (success or denial) or,
   when a dispatched call's result is genuinely ambiguous,
   **delivery_uncertain** — a distinct receipted state, never a silent
   redispatch.
6. Every terminal outcome on the permit path is an Ed25519-signed
   **receipt**; receipts link into the wallet **audit chain**.
7. **Govern**: revoke permits or keys, verify receipts and the audit
   chain, reconcile refunds — after the fact, from evidence.

## Features

### Discover

- **Caller view:** learn what tools exist, what the gateway is, and which
  signing keys verify its receipts, before holding any credential.
- **Endpoints:** `GET /v1/discover`, `GET /v1/discover/tools`,
  `GET /.well-known/agent.json`, `GET /.well-known/mcp/tools.json`,
  `GET /.well-known/trust-keys.json`, `GET /mcp/tools`.
- **Code:** `app/routers/discover.py`, `app/routers/well_known.py`,
  `app/routers/mcp_public.py`; bootstrap metadata in `app/main.py`.
- **Invariant:** a surface that is not mounted is not advertised — dormant
  and proof surfaces (below) never appear in discovery while disabled.

### API keys (authenticate)

- **Caller view:** a wallet-scoped key is the caller's identity; the wedge
  contract is "send the API key" — there is no second login story on the
  core path.
- **Endpoints:** `POST /v1/api-keys`, `GET /v1/api-keys/{wallet_id}`,
  `POST /v1/api-keys/rotate`, `POST /v1/api-keys/emergency-revoke`,
  `DELETE /v1/api-keys/{wallet_id}/{key_id}`,
  `GET /v1/api-keys/{wallet_id}/logs`.
- **Code:** `app/routers/api_keys.py`, `app/routers/keys.py`,
  `app/core/auth.py`, `app/services/api_key_service.py`.
- **Invariant:** a revoked or unknown key authorizes nothing; tenant
  isolation holds — a key only ever sees its own wallet.

### Wallets (sponsor and agent)

- **Caller view:** a sponsor wallet funds one or more agent wallets; every
  debit lands on a wallet with a spend ceiling.
- **Endpoints:** `POST /v1/billing/wallets/sponsor`,
  `POST /v1/billing/wallets/agent`, `GET /v1/billing/wallets`,
  `GET /v1/billing/wallets/{wallet_id}`,
  `GET /v1/billing/ledger/{wallet_id}`.
- **Code:** `app/routers/billing.py`, `app/services/billing_engine.py`,
  `app/services/agent_money.py`.
- **Invariant:** lifetime debits never exceed the wallet's max spend; one
  governed operation key never describes two different debits.

### Quotes

- **Caller view:** price a prospective call before committing a permit to
  it.
- **Endpoints:** `POST /v1/quotes`, `GET /v1/quotes/{quote_id}`,
  `GET /v1/me/quotes`.
- **Code:** `app/routers/quotes.py`, `app/trust/quotes.py`,
  `app/services/pricing.py`.
- **Invariant:** a quote is a price statement, not an authorization — it
  moves no money and dispatches nothing.

### Permits (authorize)

- **Caller view:** a permit scopes an agent to named tools, a budget, and
  an expiry. Permit *requests* let an agent ask; a human or sponsor
  approves, and the approval can be rendered as an approval card.
- **Endpoints:** `POST /v1/permits`, `GET /v1/permits`,
  `GET /v1/permits/{permit_id}`, `POST /v1/permits/verify`,
  `POST /v1/permits/{permit_id}/revoke`,
  `GET /v1/permits/{permit_id}/receipts`, `POST /v1/permit-requests`,
  `GET /v1/permit-requests/{request_id}`,
  `GET /v1/permit-requests/{request_id}/card`, `GET /v1/me/permits`,
  `GET /v1/me/permit-requests`.
- **Code:** `app/routers/permits.py`, `app/routers/permit_requests.py`,
  `app/services/permits.py`, `app/services/permit_requests.py`,
  `app/trust/permits.py`, `app/services/human_approval.py`.
- **Invariant:** tools are named by registry public ID, never by literal
  display name (correction-to-check Rule 2); scope, budget, and expiry are
  checked before any dispatch or debit; a revoked permit authorizes
  nothing. (Action-permit *issuance* — `permits.action_router` — is
  deliberately not mounted; see `app/main.py`.)

### Governed invoke (the MCP path)

- **Caller view:** the one consequential call. Present a permit and an
  idempotency key; the gateway dispatches to the configured upstream MCP
  tool at most once and debits at most once.
- **Endpoints:** `POST /mcp/tools/{service_id}/invoke`,
  `POST /mcp/messages` (JSON-RPC transport), `GET /mcp/tools`,
  `GET /mcp/tools/{service_id}`; the standard MCP endpoint in
  `app/routers/mcp_standard.py` is mounted only when
  `ENABLE_STANDARD_MCP_ENDPOINT` is on.
- **Code:** `app/routers/mcp.py`, `app/routers/mcp_standard.py`,
  `app/services/idempotency.py` (key claim, replay, reconciliation),
  `app/services/mcp_dispatch_attempts.py`,
  `app/services/upstream_mcp.py`, `app/idempotency_gate.py`.
- **Invariants:** one accepted idempotency key yields at most one gateway
  dispatch and at most one ledger debit; a replay returns the original
  result and receipt; the same key with a changed payload fails closed
  with an error and no new receipt; the dispatch is claimed before the
  send (the dispatch fence), so a crash cannot produce a second dispatch.

### delivery_uncertain (crash semantics)

- **Caller view:** when a dispatched call's outcome is genuinely ambiguous
  (the upstream may or may not have run it), the caller gets a receipted
  `delivery_uncertain` state instead of a guess or a duplicate.
- **Endpoints:** surfaced on the invoke response and on the receipt for
  the attempt; reconciliation status is read back through the receipts
  endpoints.
- **Code:** `app/services/mcp_dispatch_reconciliation.py`,
  `app/services/upstream_reconcile.py`, `app/services/idempotency.py`;
  operator procedure in `docs/delivery-uncertain-reconcile-worker.md`.
- **Invariant:** an ambiguous outcome is never automatically
  redispatched; reconciliation is external and authoritative (the
  upstream's own record decides), and the state is receipted either way.

### Metering and charge

- **Caller view:** usage is metered per governed call and charged to the
  agent wallet; the ledger is the caller's own record of every debit.
- **Endpoints:** `POST /v1/billing/charge`, `GET /v1/billing/pricing`,
  `GET /v1/billing/ledger/{wallet_id}`.
- **Code:** `app/services/billing_engine.py`,
  `app/services/governed_metering.py`, `app/trust/metering.py`.
- **Invariants:** denied calls are never charged; a call that provably
  never dispatched is refunded — refunds are reconciled in
  `app/services/refund_reconciliation.py` and listed at
  `GET /v1/receipts/reconciliation/refunds`.

### Receipts

- **Caller view:** the signed evidence of a terminal outcome — what was
  authorized, what ran, what it cost, and how it ended.
- **Endpoints:** `GET /v1/receipts`, `GET /v1/receipts/{receipt_id}`,
  `GET /v1/receipts/{receipt_id}/evidence`,
  `GET /v1/receipts/{receipt_id}/portable`,
  `GET /v1/receipts/permit/{permit_id}`, `POST /v1/receipts/verify`,
  `GET /v1/evidence/{receipt_id}`, `GET /v1/me/receipts`.
- **Code:** `app/routers/receipts.py`, `app/routers/evidence.py`,
  `app/services/receipts.py`, `app/trust/receipts.py`; signing in
  `app/trust/signing.py`, `app/services/signing_keys.py`,
  `app/services/kms_signer.py`.
- **Invariant:** once a call has a valid permit and an executable tool,
  every terminal outcome on that path — success, denial, failure, or
  genuine ambiguity — carries an Ed25519-signed receipt. Requests refused
  before that point (no permit, unknown permit, unknown tool) may end
  without one; that boundary is stated in the README and is deliberate.

### Offline receipt verification

- **Caller view:** verify a receipt's signature without calling the
  gateway — fetch the trust keys once, verify locally forever.
- **Endpoints / artifacts:** `GET /.well-known/trust-keys.json`,
  `GET /v1/signing-keys/active`, `GET /v1/signing-keys/{key_id}`; the
  portable receipt form at `GET /v1/receipts/{receipt_id}/portable`.
- **Code:** `b2a_sdk/src/b2a_sdk/receipt_verifier.py` and the `verify_cli`
  in `b2a_sdk/src/b2a_sdk/verify_cli.py`; server-side equivalent at
  `POST /v1/receipts/verify`.
- **Invariant:** verification depends only on the receipt and the
  published signing keys — never on gateway availability or goodwill.

### Audit chain

- **Caller view:** the tamper-evident, hash-linked record of control-plane
  events behind the receipts.
- **Endpoints:** `GET /v1/audit/events`, `GET /v1/audit/summary`,
  `POST /v1/audit/verify-chain`, `GET /v1/me/audit/events`.
- **Code:** `app/routers/audit.py`, `app/services/audit_chain.py`
  (hash-linked, signed, optimistic compare-and-set on the chain head),
  `app/trust/audit_chain.py`, `app/audit/lightweight.py`.
- **Invariant:** events are append-only and hash-linked; a rewritten or
  reordered history fails `verify-chain`.

### Policies and human approval (govern)

- **Caller view:** policy decides allow/deny before any debit; a permit
  can route every invoke through a human-approval gate, which pauses the
  invoke on a retryable condition and releases the idempotency key so the
  same invoke can be retried after approval.
- **Endpoints:** the policies router (`app/routers/policies.py`); approval
  state rides the permit-request and invoke responses.
- **Code:** `app/policy/decisions.py`, `app/policy/jev_guard.py`,
  `app/services/governance.py`, `app/services/human_approval.py`,
  `app/services/approval_card.py`.
- **Invariant:** policy is evaluated before dispatch and before debit —
  a denial is a terminal, receipted outcome, not a charge.

### Preflight

- **Caller view:** a launch-readiness check a caller runs before going
  live against the gateway.
- **Endpoints:** `POST /v1/launch/preflight`.
- **Code:** `app/routers/preflight.py`, `app/services/preflight.py`.
- **Invariant:** preflight reports; it authorizes nothing and moves no
  money.

### Health and operator surfaces

- **Caller view:** liveness, readiness, dependency health, and the state
  of the duplicate guard, for operators and monitors.
- **Endpoints:** `GET /health`, `GET /health/ready`,
  `GET /health/dependencies`, `GET /health/duplicate-guard`,
  `GET /` (service index / operator evidence index).
- **Code:** endpoint definitions in `app/main.py`; health logic in
  `app/core/health.py`.
- **Invariant:** health answers describe the deployment truthfully —
  dependency failures surface as not-ready, never as a green lie.

## What is *not* on the caller-facing map

`app/main.py` mounts three tiers. Only the core trust routers above are
mounted in a production deployment (`ENABLE_PROOF_SURFACES=false`):

- **Dormant trust surfaces** — real features with no active customer
  demand, unmounted and unadvertised in production: JWT exchange
  (`app/routers/auth.py`), KYC (`app/routers/kyc.py`), the budget planner
  (`app/routers/planner.py`), pods (`app/routers/pods.py`), x402
  settlement (`app/routers/x402.py`), and the billing expansion router
  (transfers, top-ups, child/swarm wallets).
- **Proof surfaces** — frozen scaffolding (AWI, IoT bridge, media,
  content generation, oracle, sandbox, telemetry, and friends), mounted
  only with `ENABLE_PROOF_SURFACES=true`. They are not the product and
  must not be described as such; see `docs/PROOF_SURFACES.md`.

## Where this map disagrees with other prose

- The README banner says this repository is archived and development
  continues in `agentmiddleware/agent-middleware`. The code disagrees:
  this repo's `main` is live — it carries the merged correction-to-check
  graduation (PR #869, 2026-12-13), its CI runs on every push, and the
  staging gateway's deployment history is separate. Treat the banner as
  stale until a human reconciles it; do not repeat the archive claim as
  fact.
- Positioning sometimes leads with signed receipts. Per `AGENTS.md` and
  `WEDGE.md`, signed offline-verifiable receipts are table stakes; the
  wedge is exactly-once economic authorization at the gateway boundary
  (one key → at most one dispatch and one debit). This map orders the
  loop accordingly.
