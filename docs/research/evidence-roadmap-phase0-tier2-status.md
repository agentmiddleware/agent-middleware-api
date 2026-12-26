# Evidence Roadmap — Phase 0 / Tier-2 Slice Status
> **Capability-freeze exception (AGENTS.md).** This work is measurement instrumentation for the founder-directed AMW evidence roadmap (2026-12-14), not a new customer-facing capability: it adds no production code path, no API surface, and no customer workflow. Its purpose is to produce the evidence — permit-enforcement measurements, provider-truth reconciliation, receipt verification semantics — that design partners and diligence reviewers have asked AMW to substantiate before any claim is made on the strength of the existing mechanisms. It is maintained under the roadmap's claim ladder: nothing in this package may be cited publicly until the gated staging measurements behind it have run. Approved: Christopher Sellers, founder, 2026-12-21.


Companion to [evidence-roadmap-2026-12-14.md](evidence-roadmap-2026-12-14.md).
This page records what the first implementation slice actually ships, and —
per the roadmap's claim ladder (§5) — what it does **not** entitle AMW to
claim.

## What this slice ships

| Roadmap item | Status in this slice |
|---|---|
| Phase 0.1 — Permit decision log | **Module only** (`app/evidence/decision_log.py`): structured record type (permit, tool, request-key hash, decision, namespaced `reason_code`, `charge_state`, `retry`, `replayed`, spend before/after, permit expiry, payload hash, trace ID), JSONL + in-memory writers, roll-up by decision / reason code / charge state. `outcome.delivery_uncertain` is distinguishable from retryable denials by its fields alone (`charge_retained` + `retry=never`, enforced at construction). **Not wired into the invoke hot path.** |
| Phase 2.1 — Tier labeling | The trust ladder is documented in the roadmap; code implements Tier 2 only, as a prototype. Tier 0 remains the live receipt. |
| Phase 2.2 — Receiver co-signed receipt prototype | **Prototype** (`app/evidence/cosigned_receipts.py`): receiver outcome statement (tool, request-key hash, provider, provider object ID, amount, effect status, timestamp), signed by a receiver key that must differ from the gateway key; gateway counter-signature over the pair; `receiver_statement_presence` is a first-class field with an explicit `absent` state. Offline verifier reports each axis separately (gateway signature, receiver signature, counter-signature, agreement on key hash / amount / provider object ID, and effect status against the gateway decision) and carries the claim-boundary note verbatim. |
| Phase 0.2 — Receipt → trace integrity (PR #874 gap) | **Not in this slice.** Still Christopher's fix-or-waive decision. |
| Phase 0.3 — Provider-truth reconciliation | **Not in this slice.** Tier 1 remains unbuilt; Tier 2's compromised-receiver case depends on it (see roadmap §2.2). |
| Phase 1A — Permits battery | **Not run.** The decision log is its instrumentation prerequisite, nothing more. |

Verifier presence semantics (fix round 1, Bugbot Medium on PR #877): `receiver_statement_presence` is `present` whenever a receiver statement exists — including when its signature is missing, in which case the receiver-signature axis FAILs naming the missing signature and the agreement axes are still computed from the statement; `absent` is reserved for no statement at all (receiver axis `absent`, agreement axes `not_checked`).

Verifier semantics (fix round 3, independent second-opinion review on PR #877): the verifier also checks the receiver's `effect_status` against the gateway's `decision` (`agreement_effect_status` — PASS only for allow+`committed` or non-allow+`not_committed`, FAIL otherwise, `not_checked` when no receiver statement exists), and the report's `to_dict()` surfaces `gateway_decision` and `receiver_effect_status` next to the axes; agreement axes report `not_checked`, not a vacuous PASS, when both statements omit the field; `PermitDecisionRecord.from_dict` parses `replayed` strictly (a non-boolean value raises rather than coercing, so hand-edited JSONL cannot silently inflate replay counts).

## Tier-2 wiring slice (2026-12-24)

The prototype above is now wired to a real receiver in the repo's
test/staging context: AMW's own financial-tools receiver (the
refund-partner fixture, `tests/support/mcp_refund_partner_app.py`),
reached through the governed upstream-MCP dispatch path.

- **Receiver side.** When the receiver process holds its own signing
  key (`MCP_REFUND_PARTNER_RECEIPT_SIGNING_KEY_B64`, a seed that exists
  only in the receiver's environment), a normally-returning call signs
  its outcome statement and returns it in the result `_meta` under
  `io.agentmiddleware/receiver_attestation`. Unset: no attestation,
  behavior unchanged. The fixture still deploys standalone; the
  signing code is self-contained in the fixture file.
- **Gateway side.** The upstream adapter extracts the attestation from
  `_meta` with bounded shape checks (the provider-request-id
  pattern). After a successful dispatch's Tier-0 receipt is written,
  `app/services/tier2_cosigned.py` builds the gateway decision
  statement (its receipt hash is the SHA-256 of the Tier-0 receipt's
  exact signing input), signs the statement and the pair with the
  gateway's active key, and persists the co-signed receipt as a
  chained audit event (`evidence.tier2_cosigned_receipt`) linked to
  the receipt and dispatch attempt. No database migration: the audit
  events table already exists.
- **Custody enforcement.** With `TIER2_RECEIVER_PUBLIC_KEY_B64`
  configured, the gateway refuses to counter-sign when that key
  equals the gateway's own active public key (same-key custody) or
  when the receiver's signature does not verify against it.
- **Flag.** `TIER2_COSIGNED_RECEIPTS_ENABLED` defaults to false; with
  it off, nothing changes. A wiring failure never fails the invoke.
  A receiver that issues no statement produces a persisted receipt
  whose receiver statement is `absent`, surfaced as such.
- **Claim ladder unchanged.** This wiring proves the deployment
  mechanics in a test/staging context with fixture keys. Production
  receipts remain Tier 0 until a production deployment runs a real
  receiver with genuinely separate key custody.

## Claim ladder — what this slice unlocks

**Nothing.** Per roadmap §5, this slice unlocks no new public claim:

- Permits remain "specified and enforced; request keys and budgets are
  measured." No measured permit claim exists until the Phase 1A battery runs
  and is graded from server/provider state.
- Receipts remain Tier 0 in production. The Tier-2 wording ("co-signed by
  the receiving service, verifiable offline; a fabricated gateway-only
  receipt fails verification") is unlocked only when the prototype is wired
  to a real receiver with genuinely separate key custody — this prototype
  signs with in-process keys and proves the *mechanism*, including its
  adversarial cases, not a deployment.
- Never, at any tier: exactly-once, and "a receipt proves the effect was
  safe or correct." The verifier's report states this boundary on every
  result.

## Non-goals of this slice

No gateway hot-path wiring, no database migration, no deploy, no key or
permit minting, no staging spend. Each remains a separate, gated step.
