# Refund Partner Fixture On Staging

A non-idempotent, refund-style MCP upstream for exactly-once reviews. The echo
tool is idempotent by construction, so it cannot show whether gateway
exactly-once behavior reaches a real remote side effect. This fixture commits a
countable refund per dispatch. Synthetic fixture only; not for production.

It is test support (`tests/support/mcp_refund_partner_app.py`) and must never be
added to the production image. The steps below deploy it as its own Railway
service in the **staging** environment only.

## Behavior

- Tool `partner.refund(refund_ref, amount_cents, after_effect="none", hang_seconds=90)`.
- Reads the forwarded `_meta["io.agentmiddleware/idempotency_key"]` and
  `_meta["io.agentmiddleware/invocation_id"]`; both are required.
- `POST /__stress/mode {"honor_idempotency": true|false}` switches at runtime.
  Off: each dispatch commits a new effect. On: a repeated key returns the first
  effect, and the same key with different arguments is rejected.
- `after_effect`: `none` returns, `error` raises after the effect is committed,
  `hang` holds the response after the effect is committed. `hang_seconds`
  defaults to 90 (max 600) and must exceed the gateway's
  `MCP_UPSTREAM_CALL_TIMEOUT_SECONDS` (default 30) by a wide margin, or the
  response can win the race and the call will not end as `delivery_uncertain`.
- `GET /__stress/health` and `GET /__stress/effects[?refund_ref=...]` report
  counts, total cents refunded, and the effect rows. `/__stress/effects`
  returns at most 1000 rows; `count` is the true total, `returned` is the row
  count, and `truncated` says whether rows were cut. All `/__stress/*` routes
  require the `X-MCP-Refund-Control` header.
- Tier-2 outcome attestation (optional): with
  `MCP_REFUND_PARTNER_RECEIPT_SIGNING_KEY_B64` set to a base64 Ed25519 seed
  held only by this service, a normally-returning call signs an outcome
  statement with that key and returns it in the result `_meta` under
  `io.agentmiddleware/receiver_attestation` (`MCP_REFUND_PARTNER_RECEIPT_KEY_ID`
  labels the key, default `refund-partner-receipts-v1`). The gateway
  counter-signs it into a Tier-2 co-signed receipt only when its
  `TIER2_COSIGNED_RECEIPTS_ENABLED` flag is on. Unset: no attestation.
- `POST /status` is the delivery-uncertain status probe. It uses the same
  bearer as `/mcp` (`MCP_REFUND_PARTNER_BEARER_TOKEN`). Body
  `{"tool","invocation_id","idempotency_key"}`. An effect row for that
  invocation id and key answers `200 {"status":"executed", ...echoed ids}`,
  including while `hang` is still holding the response after the effect
  committed. A decision row written before any effect, and still open,
  answers `{"status":"pending"}` (the gateway treats that as unknown). That
  same row, completed with no effect row, answers
  `{"status":"not_executed"}`. No row at all answers `{"status":"unknown"}`.
  A missing record is not `not_executed`: an erased database cannot prove
  the invocation was observed and finished without an effect.

## Reconcile pilot

Staging steps for the delivery-uncertain reconcile worker, which calls this
fixture's `POST /status`:
[reconcile-staging-pilot.md](reconcile-staging-pilot.md).

## Deploy (staging only)

Run from a machine with the Railway CLI logged in to the project.

```sh
scripts/build_refund_partner_bundle.sh /tmp/refund-partner-bundle
cd /tmp/refund-partner-bundle

railway link            # project agent-middleware-api, environment staging
railway add --service partner-refund-staging
railway domain --service partner-refund-staging   # note the hostname

railway volume add --service partner-refund-staging --environment staging \
  --mount-path /data

BEARER="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
CONTROL="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
railway variables --service partner-refund-staging --environment staging \
  --set "MCP_REFUND_PARTNER_ALLOWED_HOST=<hostname from the domain step>" \
  --set "MCP_REFUND_PARTNER_BEARER_TOKEN=$BEARER" \
  --set "MCP_REFUND_PARTNER_CONTROL_TOKEN=$CONTROL" \
  --set "MCP_REFUND_PARTNER_DB_PATH=/data/refund-partner.sqlite3"

railway up --service partner-refund-staging --environment staging
```

Notes:

- `MCP_REFUND_PARTNER_DB_PATH` must be a file on the Railway volume mounted at
  `/data`. The pilot requires that volume. `/tmp` is erased when the service
  restarts or redeploys. Effect rows and the pre-effect decision rows then
  disappear together, and `POST /status` answers `unknown` for invocations
  this database can no longer prove. Do not point the path at ephemeral disk.
- Keep `$BEARER` and `$CONTROL` out of commits and chat. Give the control token
  to the reviewer by a private channel.

## Point the staging gateway at it

The gateway supports exactly one upstream. This replaces the echo upstream on
`api-service-staging`; record the current values first so they can be restored.

| Variable | Value |
| --- | --- |
| `MCP_UPSTREAM_URL` | `https://<refund partner hostname>/mcp` (match the form the echo value uses) |
| `MCP_UPSTREAM_BEARER_TOKEN` | the `$BEARER` value above |
| `MCP_UPSTREAM_TOOL_NAME` | `partner.refund` |
| `MCP_UPSTREAM_PUBLIC_TOOL_ID` | a new public tool id for the refund tool |
| `MCP_UPSTREAM_CREDITS_PER_CALL` | unchanged unless the reviewer asks |

Permits issued for the echo tool do not authorize the refund tool; the reviewer
needs new permits for the new public tool id.

## Verify

```sh
curl -s -H "X-MCP-Refund-Control: $CONTROL" https://<hostname>/__stress/health
```

Expect `status: ok`, `honor_idempotency: false`, and `effect_count: 0`. Then run
the reviewer scenarios and read `/__stress/effects` to count real side effects.

## Roll back

Restore the recorded echo values for the five variables above on
`api-service-staging`. The refund service can stay or be removed.
