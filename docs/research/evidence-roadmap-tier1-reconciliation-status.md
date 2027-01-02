# Evidence Roadmap — Tier-1 Reconciliation Status (Phase 0.3)
> **Capability-freeze exception (AGENTS.md).** This work is measurement instrumentation for the founder-directed AMW evidence roadmap (2026-12-14), not a new customer-facing capability: it adds no production code path, no API surface, and no customer workflow. Its purpose is to produce the evidence — permit-enforcement measurements, provider-truth reconciliation, receipt verification semantics — that design partners and diligence reviewers have asked AMW to substantiate before any claim is made on the strength of the existing mechanisms. It is maintained under the roadmap's claim ladder: nothing in this package may be cited publicly until the gated staging measurements behind it have run. Approved: Christopher Sellers, founder, 2026-12-21.

Companion to `docs/research/evidence-roadmap-2026-12-14.md` § Phase 0.3 /
Tier 1, and to the Phase 0 + Tier-2 prototype (decision log and receiver
co-signed receipts). This note records what the Tier-1 slice in
`app/evidence/reconciliation.py` does, what it does not establish, and
where it sits on the claim ladder.

## What this slice is

An additive, offline reconciliation module. It takes two inputs — gateway
ledger entries (request-key hash, tool, provider, amount, charge state,
provider object id when known) and provider read-back records (provider,
object id, amount, status) — and emits one verdict per entry:

- `matched` — gateway ledger and provider books agree on the charge;
- `amount_mismatch` — both books record the charge, at different amounts;
- `missing_at_provider` — the gateway claims a charge the provider's books
  do not show as committed;
- `missing_at_gateway` — the provider's books show a committed charge with
  no gateway ledger entry (a second provider record under an object id
  that already matched also lands here: that is what a duplicated charge
  looks like in provider books);
- `provider_unknown` — the charge could not be checked: the provider's
  read-back was unavailable, no read-back was supplied, or the gateway
  entry carries no provider object id to join on. Unknown is a verdict,
  never a silent match.

Verdicts are per-entry data. The report's roll-up is counts by verdict and
by provider; there is deliberately no aggregate pass/fail field, so a run
with one mismatching entry cannot be summarised as "reconciled".

Read-back arrives through a `ProviderReadback` interface. The only
implementation shipped is `FakeProvider`, a deterministic in-memory
provider for tests — including an `amount_scale` knob that simulates a
provider systematically mis-reporting amounts (the Token Budgets
charge-truthfulness assumption, A7: under-reporting by a factor of two),
and an unavailable mode that surfaces as `provider_unknown` verdicts
rather than an exception or a match. **This slice makes no live
Stripe/PayPal/API calls anywhere.**

## What Tier 1 does and does not establish

Tier 1 narrows the charge-truthfulness exposure for **ledger-backed
providers**: if a provider's books are the second system of record for a
charge, a gateway ledger that disagrees with them — fabricated charges,
duplicated charges, systematically mis-reported amounts — is detectable
after the fact, per entry, from data rather than trust.

Tier 1 does **not**:

- certify tool effects that have no provider ledger — most tool effects
  are not charges, and nothing here is evidence about them;
- prove a matched charge was *correct* — that the amount was the right
  amount, the action was authorised, or the effect was safe. A match
  establishes that two records agree, in the same way a receipt
  establishes procedure rather than effect safety;
- prevent anything in real time. Reconciliation is detective, not
  preventive; it runs after the fact and its value is that disagreements
  surface as named verdicts instead of remaining invisible;
- say anything about a provider whose read-back was unavailable beyond
  `provider_unknown`. Silence from a provider is recorded as silence.

## Claim ladder

This slice unlocks **no new public claim**. It is Phase 0.3's data
plumbing: the Tier-2 compromised-receiver test in the roadmap depends on
an independent check of exactly this kind, and the Phase 1 permits study's
budget cells will grade against reconciled books rather than the
gateway's ledger alone. Production receipts remain Tier 0 until Tier 2 is
wired to a real receiver with separate key custody; Tier 1 changes no
production behaviour and is not wired into the gateway invoke path.

## Package note

`app/evidence/__init__.py` in this branch is intentionally empty. The
Phase 0 + Tier-2 branch gives the package an `__init__` that imports the
decision-log and co-signed-receipt modules, which do not exist on main
yet; importing them here would break this branch standalone. When both
branches have landed, the package `__init__` should be unified to export
all three modules.
