---
applyTo: "app/trust/**,app/services/permits.py,app/services/permit_requests.py,app/services/action_permits.py,app/services/receipts.py,app/services/idempotency.py,app/services/governed_metering.py,app/services/billing_engine.py,app/services/mcp_dispatch_attempts.py,app/services/mcp_dispatch_reconciliation.py,app/services/refund_reconciliation.py,app/services/audit_chain.py,app/services/audit_log.py,app/services/shadow_ledger.py,app/routers/permits.py,app/routers/permit_requests.py,app/routers/receipts.py,app/routers/webhooks.py,app/routers/http_idempotency.py,app/routers/mcp.py,app/routers/mcp_public.py,app/routers/mcp_standard.py,app/idempotency_gate.py,tests/test_permits.py,tests/test_receipts.py,tests/test_idempotency.py,tests/test_mcp_trust.py,tests/test_refund_reconciliation.py,tests/test_audit_chain.py,tests/test_permit*.py,tests/test_*webhook*.py,tests/test_*meter*.py"
---

# Trust-plane path instructions

You are editing **security- and accounting-critical** trust-plane code. Read
`AGENTS.md`, `app/services/AGENTS.md`, and `docs/feature-map.md` before changing
behavior. Prefer vertical slices with negative-path tests in the same PR.

## Layout (this repo)

| Concern | Primary locations |
| --- | --- |
| Trust façade / adapters | `app/trust/` (`permits.py`, `receipts.py`, `idempotency.py`, `metering.py`, …) |
| Service implementations | `app/services/permits.py`, `receipts.py`, `idempotency.py`, `governed_metering.py`, `billing_engine.py`, `mcp_dispatch_*.py`, `refund_reconciliation.py`, `audit_*.py` |
| HTTP surface | `app/routers/permits.py`, `permit_requests.py`, `receipts.py`, `webhooks.py`, `http_idempotency.py`, `mcp*.py` |
| Idempotency gate | `app/idempotency_gate.py` |
| Invariant tests | `tests/test_permits.py`, `test_receipts.py`, `test_idempotency.py`, `test_mcp_trust.py`, `test_refund_reconciliation.py`, `test_audit_chain.py` |

## Permits

- Scope tightly: tool, budget, tenant, expiry, revocation.
- Name tools by **registry public ID** resolved at runtime — never mint/scope/verify
  with a literal display name (correction Rule 2 /
  `scripts/check_literal_tool_names.py`).
- Unauthorized, expired, revoked, and over-scope paths must fail closed with tests.

## Receipts

- Every path that finalizes or reconciles must leave a receipted state.
- Preserve offline-verifiable signing; do not weaken key handling or claim checks.
- Receipt claims must bind to the same tool identity the permit used.

## Metering / billing

- Exactly-once debit binding: one accepted idempotency key → at most one ledger
  debit. Denied calls are never charged; provably-undispatched calls are refunded.
- Retries must not double-charge. Over-budget invocations fail closed.
- Usage events must link to the correct permit / tool / action / tenant.

## Idempotency / dispatch

- Replay of the same key returns the original outcome; never a second dispatch
  or second debit for an accepted key.
- Ambiguous post-dispatch outcomes that successfully finalize or reconcile
  become receipted `delivery_uncertain` — **never** automatic redispatch.
  If receipt writing itself fails after dispatch, fail closed into manual
  review rather than claiming a receipt or redispatching. Reconciliation is
  external and authoritative.
- Local governed tools fail closed into manual review; they have no dispatch
  state machine. Upstream MCP tools use the dispatch attempt / reconciliation
  services.

## Webhooks

- Authenticate and authorize delivery; treat payload as untrusted input.
- Deduplicate by delivery identity; retries must not create duplicate side effects
  or ledger entries.
- Do not log secrets or full credential material.

## Required tests for trust-plane edits

Include (as applicable): retry/idempotency, unauthorized/cross-tenant denial,
expired/revoked credentials, over-budget, no double-charge, ambiguous-outcome
no-redispatch, and webhook replay safety. Run and paste evidence:

```bash
# Required for every trust-plane PR (paste output under Verification):
make trust-release-gate

# Additional focused proofs (not a substitute for the gate):
.venv/bin/pytest tests/test_permits.py tests/test_receipts.py tests/test_idempotency.py tests/test_mcp_trust.py -q --tb=short
```

## Hard no

- Do not skip/`xfail`/weaken trust invariant tests or edit CI gate workflows to
  pass.
- Do not swallow exceptions silently (Rules 1 and 4).
- Do not add new core capabilities without customer-validation evidence
  (`AGENTS.md`).
