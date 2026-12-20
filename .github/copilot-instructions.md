# Copilot instructions — agent-middleware-api

This repository is a **governed trust plane** for agent-to-tool actions, not a
generic agent backend. Prefer `AGENTS.md` over marketing copy when they
disagree. When behavior and prose disagree, **code wins**.

## Core loop (product invariant)

Every change must support:

> discover → authenticate → authorize → invoke → meter → receipt → audit → govern

If a feature does not strengthen this loop, question whether it belongs in the
main wedge. Lead with **exactly-once economic authorization** at the gateway
boundary (one accepted idempotency key → at most one upstream dispatch and at
most one ledger debit, linked by one persisted chain, with a receipt on every
finalizing path). Signed receipts are table stakes, not the differentiator.

## Customer-validation freeze

Active milestone: 30-day customer validation (`docs/30-day-customer-validation.md`).

**No new core capability without documented evidence from a named prospective
customer.** Work may proceed without that evidence only when it is:

- a security or correctness fix
- a reliability fix in the existing one-tool loop
- a documentation or integration fix required to complete an active pilot
- maintenance required to keep existing release gates green

Demo enthusiasm, competitor parity, and speculative roadmap requests are not
evidence. Do not unfreeze capabilities without a named prospect, concrete tool,
documented blocker, owner/date, and the smallest vertical slice that clears it.

## Correction-log rule

Corrections of recurring agent mistakes are logged in `docs/correction-log.md`.
When a mistake repeats, convert it into a **deterministic check** (or design the
failure mode away) per `docs/correction-to-check-rules.md` — do not only add
more prose.

Standing rules (blocking in CI):

1. No blind/silent `except` (Ruff `BLE001` / `S110` / `S112`)
2. No literal tool names in permit-minting code (`scripts/check_literal_tool_names.py --strict`)
3. `# type: ignore` must carry an error code (Ruff `PGH003` + mypy)
4. A `# noqa: BLE001` handler must still log or re-raise (`scripts/check_noqa_log_or_raise.py --strict`)

If this PR fixes a repeated agent mistake, append a row to the correction log
in the same PR (or link the existing entry in the PR template).

## PR Validation and Verification (required)

The PR template (`.github/pull_request_template.md`) has both **Validation**
and **Verification** sections.

- **Validation**: checklist of commands relevant to the change (pytest,
  OpenAPI/sim inventory checks, docs, and for trust-plane work
  `make trust-release-gate`).
- **Verification** (FR10): paste **actual command output** — pass/fail counts,
  exit codes, or CI/artifact links. Review reads verification artifacts, not
  intentions.

CI job `pr_verification` runs:

```bash
python scripts/check_pr_verification.py "$PR_BODY_FILE"
```

A missing, empty, or placeholder-only `## Verification` section fails the PR.
Never leave the template line
`Replace this line with the commands you ran and what they printed.`

## Trust-plane change flags

Treat these areas as security- and integrity-critical; include negative-path
tests (invalid input, unauthorized access, cross-tenant denial):

- permits / permit requests / action permits
- receipts / signing / evidence
- metering / billing / refunds
- idempotency / replay protection
- audit chain / audit log
- governed MCP dispatch / reconciliation (`delivery_uncertain` is first-class;
  never auto-redispatch an ambiguous post-dispatch outcome)
- webhooks
- tenants / auth / keys / secrets
- CI/CD, deployment, migrations

For every trust-plane PR, run `make trust-release-gate` and paste its output
under Verification. Focused proofs from `docs/PROOF_MATRIX.md` are additional
checks, not substitutes for the release gate.

Path-specific guidance lives in
`.github/instructions/trust-plane.instructions.md`.

## Root-cause / no-weakened-tests discipline

- Fix the **root cause**, not the symptom. Do not paper over failures with
  broader catches, silent swallows, or justification-only comments.
- **Never** skip, `xfail`, deselect, loosen assertions, delete coverage, or
  edit gate workflows (`.github/workflows/ci.yml`, release/deploy gates) to
  make CI green. If a test is wrong, fix the test with evidence; if the product
  is wrong, fix the product.
- Prefer one focused vertical slice: model/service/route change + proving tests
  + negative paths + minimal public API disruption.
- Do not introduce new dependencies unless necessary and justified.
- Do not ask for or hardcode production secrets. Local keys: static `amw_dev_`
  via `scripts/generate_static_dev_keys.py`, or
  `POST /v1/dev-keys/self-provision` on quickstart
  (`ENABLE_DEV_KEY_SELF_PROVISION=true`).

## Commands agents should know

```bash
# Lint / types (CI lint job)
ruff check .
ruff format --check .
mypy app
python scripts/check_literal_tool_names.py --strict
python scripts/check_noqa_log_or_raise.py --strict
python scripts/check_doc_references.py

# Fast product tests (prefer .venv when present)
.venv/bin/pytest tests/ -q -m "not proof and not perf"
# or: make test

# Trust-plane release gate (required for trust-plane changes)
make trust-release-gate

# PR body verification check (local dry-run)
python scripts/check_pr_verification.py /path/to/pr_body.md
```

## Reality levels (when analyzing)

Use: verified / partially verified / not verified / stubbed / demo-only /
misleading / contradicted / too early to tell. Cite files and functions;
separate README claims from code evidence.
