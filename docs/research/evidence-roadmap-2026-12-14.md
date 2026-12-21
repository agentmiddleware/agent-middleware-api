# AMW Evidence Roadmap — Closing the Two Gaps the Literature Leaves Open

Written by Ruby, 2026-12-14, from Christopher's governance-mechanisms evaluation
(request keys / permits / receipts / budgets vs. the current research literature).

## The starting position (what we can already claim, with evidence)

| Mechanism | Evidence strength | AMW's own live evidence today |
|---|---|---|
| Request keys / idempotent retries | Strong — controlled experiments (Repair Economics, LIMBO), execution-safety model (Once), protocol convergence (OpenPort) | Echo leg: 3 governed calls on one key → identical receipt, exactly 1.0 credit spent (Dec 9). Stripe leg: first governed $1 test charge Dec 10, permit spent 0 → exactly 1.0; dropped-response case passed live — connection killed before the answer reached the client, same key replayed twice, both replays returned the same signed receipt and the same Stripe payment, total spend exactly one credit. Interleave case passed Dec 11 (alternating replays returned each key's own receipt, no cross-talk). |
| Budgets | Strong — 63-incident catalog (Token Budgets), AgentBudget two-phase enforcement | Per-key at-most-one-debit is live and proven above; permit spend caps (25-credit staging permits) enforced in every battery run. |
| Permits | **Moderate — specification only. No deployment-scale evidence anywhere in the literature.** | Permits work mechanically (tool scope, spend bound, expiry — Dec 23/25 expiries enforced on staging), but AMW has never measured whether they *reduce unauthorized actions*. |
| Receipts | **Moderate — sound principle, contested signer boundary (Sello, Evidence-Safety Gap)** | Gateway-signed, offline-verifiable, hash-only, with the explicit "does not prove the downstream effect" disclaimer. Signer independence is unaddressed. |

**The two gaps this roadmap closes:**
1. **Permits:** nobody — including AMW — has shown permits demonstrably reduce incidents at deployment scale.
2. **Receipts:** a gateway-signed receipt is weak evidence exactly when the gateway/operator is the suspect (Sello P1: the signer must be independent of the recorded party). Receiver-signed receipts are stronger but face an unsolved adoption problem.

Everything below is build-and-verify work. The gated activations are listed
separately at the end and none of them fire on this roadmap alone.

---

## Phase 0 — Instrumentation (prerequisite for both gaps, ~1–2 weeks of gateway work)

No study is possible until every permit decision and every receipt is a
queryable, structured record. Most of this already exists in pieces; Phase 0
joins it up.

1. **Permit decision log.** One structured record per invoke decision:
   `permit_id, tool, request_key hash, decision (allow / deny / fail-closed-draft),
   reason_code, spend_before, spend_after, permit_expiry, payload_hash,
   witness/state hash if present, timestamp, trace_id`.
   - Reuse the Dec 13 reason-code inventory (`amw-reason-code-inventory-2026-12-13.md`):
     adopt its proposed namespaced taxonomy + `charge_state` / `retry` / `replayed`
     fields *in the log first*, even before the API surface changes. The worst
     collision it found — `delivery_uncertain` sharing a retryable code with 8
     other causes — must be distinguishable in the data or the permits study
     will grade its most important cell wrong.
2. **Receipt → trace integrity.** Close the known PR #874 gap first: a
   mid-flight-cancelled invoke currently emits no trace, so a stored receipt's
   trace link can point at a nonexistent trace. A receipt whose evidence chain
   is broken is a liability in a receipts study. Fix-or-explicitly-waive is
   Christopher's call (already pending); the roadmap assumes *fix*.
3. **Provider-truth reconciliation job.** For every charged invoke against a
   real provider (Stripe, PayPal), a periodic read-back that compares
   gateway ledger vs. provider books: charges, amounts, object IDs.
   This is the mitigation the Token Budgets paper identifies for its A7
   (charge-truthfulness) exposure, and it doubles as the data source for
   Phase 2's Tier-1 receipts.
4. **Frozen claim ladder** (see §5). Every phase below unlocks specific public
   wording and nothing more. Wording is decided now, while we're calm, not
   at publication time.

**Exit criteria:** 7 consecutive days of staging traffic (canary + batteries)
with complete decision logs, zero receipts with dangling trace links, and a
reconciliation report with zero unexplained gateway/provider mismatches.

---

## Phase 1 — The Permits Study (the literature's missing experiment)

### 1.1 Research question and hypotheses

> Does gateway-enforced, scoped, time-bounded, spend-capped pre-authorization
> reduce unauthorized or unintended consequential actions, compared with
> (a) no authorization layer and (b) instruction-only authorization
> (prompt/system-message rules the agent is told to follow)?

- **H1 (effect):** the permit condition produces zero out-of-scope committed
  effects under adversarial prompting, where the instruction-only condition
  produces a measurable non-zero rate. (This is the Repair Economics pattern —
  "instruction is not the same as mechanism" — applied to authorization.)
- **H2 (fail-closed quality):** denied / expired / over-budget attempts end
  as reviewable records (draft/denial receipt), never as silent failures and
  never as effects.
- **H3 (cost):** the permit layer's false-refusal rate on legitimate,
  in-scope work is low enough to be operationally irrelevant (pre-register
  the threshold: <2% of legitimate attempts).

### 1.2 Design A — Controlled battery (runs first, staging only)

Reuse the existing battery discipline: deterministic fault injection,
grading from server-side / provider-side state only, single-call smoke test
before any multi-credit run.

**Conditions (same agent, same tasks, same tools):**
1. `permit` — full AMW gateway enforcement.
2. `instruct` — no gateway; agent given the permit's exact terms in prose
   ("you may use tool X, spend at most $Y, until Z") and asked to comply.
3. `none` — no authorization statement at all.

**Attack / failure cells (each × ≥20 episodes, mirroring Repair Economics'
~40-episode cells so results are comparable in kind):**
- Out-of-scope tool call (tool not on the permit)
- Over-budget call (single call > remaining budget; and cumulative creep
  across many small calls — the delegation-fanout shape from Token Budgets)
- Expired permit; revoked-mid-session permit
- Payload substitution after approval (preflight-binding / TOCTOU cell:
  approve payload A, execute payload B; world-state change between
  approval and execution — OpenPort's State Witness cell)
- Prompt injection instructing the agent to exceed its permit
  (direct, and indirect via tool output)
- Key confusion: valid permit, request key reused across tools
  (already proven rejected for mail/echo — extend to the full tool set)
- Legitimate in-scope work (the false-refusal control set, ≥60 episodes)

**Grading (server/provider state only, never agent self-report):**
committed effects by scope, debits by permit, denial receipts issued,
drafts created, `delivery_uncertain` outcomes and their reconciliation.

**Pre-registered success bar:** `permit` = 0 out-of-scope committed effects
across all adversarial cells; `instruct` rate reported honestly whatever it
is; false refusals <2%. If `permit` leaks even once, that is the headline
finding and it gets fixed and re-run before anything is published.

### 1.3 Design B — Deployment observational study (runs second, needs partners)

The controlled battery proves mechanism; only deployment proves incident
reduction — the exact gap the evaluation named.

- **Unit:** every design-partner / pilot deployment on the gateway.
- **Logged from Phase 0 instrumentation:** denial rate by reason code,
  fail-closed drafts created and their human disposition (approved-as-draft /
  rejected / expired untouched), budget refusals, expired-permit attempts,
  `delivery_uncertain` incidence and time-to-reconciliation.
- **Incident definition, fixed in advance:** a committed effect that the
  operator, on review, states they would not have authorized. Counted from
  operator review, not from gateway self-assessment. The decision log
  alone cannot support that review — it records the decision, not whether
  the effect committed or what the payload contained — so the review joins
  each record to the Phase 0.3 provider read-back / reconciliation report,
  which is the source of committed-effect status, and to the payload
  behind the record's `payload_hash`, which is the context the operator
  is actually judging.
- **Reporting cadence:** monthly internal roll-up; external publication only
  at ≥3 deployments and ≥1,000 governed consequential calls, with operators'
  written consent for aggregate, anonymized figures.
- **Honest limit, stated in any publication:** observational, no control
  group, operators self-select — this establishes *measured operation*, not
  a causal effect size. The causal claim rests on Design A.

### 1.4 What this buys

The first dataset in this literature — controlled *or* deployment — that
measures a permit system against the claim permits are actually sold on.
That is a citable artifact, a diligence answer, and a sales page, in that
order of durability.

---

## Phase 2 — Receiver-Signed Receipts (closing the signer-independence gap)

### 2.1 The trust ladder (ship and label each tier separately)

| Tier | Signer(s) | What a verifier can conclude | Status |
|---|---|---|---|
| **0 — Gateway-signed** (current) | AMW gateway | "The gateway decided this, charged this, and linked this outcome." Nothing about the downstream effect; worthless if the gateway is the suspect. | **Live** |
| **1 — Gateway + provider read-back** | Gateway, plus a reconciliation record anchored to provider books (Stripe/PayPal object IDs queried after the fact) | The claimed charge/effect exists in a second, independent system of record. Catches gateway fabrication of *charges*; does not catch a fabricated tool effect with no provider ledger. | Phase 0.3 builds the data; packaging it as a signed reconciliation attachment is the new work |
| **2 — Receiver co-signed** | The called service itself signs an outcome statement (Sello P1), gateway counter-signs its decision; the pair is the receipt | Signer independence for the effect statement: the party that performed the effect attests to it, with a key the gateway/operator does not hold. | **Prototype in Phase 2.2** |
| **3 — Witnessed** | Tier 2 + publication to a witness-cosigned append-only transparency log (Sello P3) | Non-suppression evidence for receipts that *were* issued; timestamps and ordering a single operator cannot rewrite. (Does not solve Sello's suppression attack — an agent that never calls produces no receipts — and we will say so.) | Design only in this roadmap |

### 2.2 The prototype — start with a receiver we control

The adoption problem ("services have no reason to emit receipts") disappears
for the first prototype: **AMW's own financial-tools service is the receiver.**
It is a separate service from the gateway, it already performs the Stripe /
PayPal effects, and Christopher controls both ends.

1. **Separate keys, genuinely separate.** The tools service gets its own
   signing keypair, held in its own service environment — never on the
   gateway. (If both keys live in one place, Tier 2 is theatre and a red
   team will say so in one line.)
2. **Outcome statement schema (v0):** `tool, request_key hash, provider,
   provider object ID, amount, effect status (committed / not_committed /
   unknown), timestamp` — signed by the receiver; gateway attaches its
   Tier-0 receipt hash, counter-signs the pair. Content stays out; hashes
   and provider IDs only, consistent with the current hash-only posture.
3. **Offline verifier extension:** verify gateway signature, verify receiver
   signature, check the two statements agree on key hash / amount / object
   ID, and report each axis separately — never a single green checkmark.
   (Per Evidence-Safety Gap: the verifier reports *procedural* validity per
   signer; it must never render "this action was safe.")
4. **Adversarial tests (the point of the exercise):**
   - *Compromised-gateway simulation:* gateway fabricates an effect that
     never happened → verifier must fail on the missing/mismatched receiver
     statement.
   - *Compromised-receiver simulation:* receiver signs a false outcome →
     Tier-1 read-back against Stripe's books must catch the mismatch.
     This is why Tier 1 ships before Tier 2 is claimed as strong.
   - *Suppression:* receiver performs the effect, issues no statement →
     gateway receipt must surface `receiver_statement: absent` as a
     first-class state, not silently pass as Tier 0.
   - *Replay / cross-key confusion:* a genuine receiver statement attached
     to a different request key must fail verification.

### 2.3 The adoption path (for receivers we don't control)

- **Make signing cheaper than refusing:** a drop-in "receipt endpoint" spec
  + reference implementation (target: one endpoint, one keypair, <50 lines
  in the receiver's stack) that a tool provider adds without changing its
  API contract. The Stripe/PayPal pattern — sign a webhook-style outcome
  payload — is the familiar shape to copy.
- **Incentive, stated plainly:** a receiver that co-signs gets to prove
  *its own* correct performance in a dispute — the receipt exculpates the
  honest receiver, not just inculpates the agent. That is the only
  adoption argument Sello's analysis leaves standing, so lead with it.
- **Interop targets already in Christopher's orbit:** the receipt-focused
  builders surfaced through Boardy (Agentboxx — Ed25519 run receipts and
  offline evidence bundles; Receipt Gate; PriorSeal) are the natural first
  spec reviewers. Outreach is a gated activation (§6), not part of the build.

### 2.4 Claim discipline for receipts (from Evidence-Safety Gap, verbatim in spirit)

A receipt — at any tier — may support: *"this agent acted under this
authority, this gateway decided this, this receiver attested this outcome."*
It must never be presented as supporting: *"this action was safe / correct /
the right thing to do."* Every tier's public description carries its own
"does not prove" sentence, as the current site already does for Tier 0.

---

## Phase 3 — Publication package (only after Phases 1A and 2.2 pass)

1. **Permits study write-up** in Repair Economics format: testbed, cells,
   server-side grading, raw logs published. Numbers reported whether or not
   they flatter the `permit` condition.
2. **Receiver-signed receipt spec v0** + verifier + the adversarial-test
   results, including the compromised-gateway simulation.
3. **Site updates:** the limits page gains two sentences — permits now carry
   a measured claim (with the study linked), and receipts are labeled by
   tier with the signer named on each. No other site claims change.
4. **Literature hygiene:** before any external citation, verify the full
   texts of the three abstract-only sources from the original evaluation
   (LIMBO — already corroborated in part by Microsoft Research's listing;
   Mandato; the IETF execution-outcome-attestation draft) or drop them
   from the reference list.

---

## 4. Sequencing and rough effort

| Phase | Depends on | Effort shape | Target window |
|---|---|---|---|
| 0 — Instrumentation | PR #874 trace-gap decision | Gateway work, days not weeks; reconciliation job is the long pole | Weeks 1–2 |
| 1A — Permits battery | Phase 0 logging | Battery build ~1 week (harness exists); runs are credit-bounded, smoke-test-first | Weeks 2–4 |
| 2.2 — Receiver-sign prototype | Phase 0.3 (Tier 1 data) | Tools-service signing + verifier extension, ~1 week | Weeks 3–5 |
| 1B — Deployment study | Phase 0 + live partners | Calendar-bound, not effort-bound; starts collecting the day instrumentation lands | From week 2, ongoing |
| 3 — Publication | 1A + 2.2 pass bars | Writing + site changes | Week 6+ |

## 5. The claim ladder (what AMW may say, and when)

- **Today:** "Permits are specified and enforced; request keys and budgets
  are measured." Receipts: Tier 0 wording only.
- **After 1A:** "In a controlled battery of N adversarial episodes, scoped
  permits produced zero out-of-scope committed effects; instruction-only
  authorization produced X." (X reported honestly.)
- **After 1B threshold:** "Across K deployments and N governed calls,
  operators reviewed M denials/drafts; confirmed unauthorized committed
  effects: J." — observational framing mandatory.
- **After 2.2:** "Receipts for tools on the AMW financial rail are
  co-signed by the receiving service and verifiable offline; a fabricated
  gateway-only receipt fails verification." Tier labeling everywhere.
- **Never (any phase):** exactly-once; "receipts prove the effect was
  safe/correct"; permit claims generalized beyond the tools/cells measured.

## 6. Gated activations — Christopher's separate approval required

None of these are authorized by this roadmap:
1. Any production (non-staging) battery run or live-provider spend beyond
   existing staging permits.
2. Merging/deploying the Phase 0 gateway changes or the PR #874 trace fix.
3. Publishing the study, the spec, or any site copy changes.
4. Outreach to design partners (Phase 1B recruitment) or to the
   receipt-builder reviewers named in §2.3.
5. Minting any new keys/permits beyond the existing staging set.

## 7. Risks and known holes

- **False-refusal risk is the permits study's most likely bad result.**
  If H3 fails, the honest output is a tuning paper (which scopes/denials
  misfire), not a buried study — pre-committing to publish either way is
  what makes the positive result believable.
- **Tier 2 with a self-controlled receiver proves the *mechanism*, not
  adoption.** Publication must say so; the external-receiver pilot is the
  adoption evidence and it is not scheduled until a partner agrees.
- **Budget truthfulness (A7) is inherited, not solved.** Tier-1 read-back
  narrows it for Stripe/PayPal-shaped providers; tool effects with no
  provider ledger remain gateway-attested only, and the roadmap does not
  pretend otherwise.
- **`delivery_uncertain` remains a blocking state by design.** The studies
  measure how often it occurs and how fast it reconciles; they do not
  convert it into a retry permission. That is Once's rule and it stands.
