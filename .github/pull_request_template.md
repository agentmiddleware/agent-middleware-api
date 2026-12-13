## Summary

Describe what changed and why.

Correction log: if this PR fixes a repeated agent mistake, link the entry
in `docs/correction-log.md` here (or add the entry in this PR):
<!-- e.g. docs/correction-log.md — 2026-12-12 literal tool name entry -->

## Type of Change

- [ ] feat
- [ ] fix
- [ ] docs
- [ ] refactor
- [ ] test
- [ ] chore

## Validation

- [ ] `pytest -q`
- [ ] `python scripts/export_openapi.py --check` (or refreshed `docs/openapi.json`)
- [ ] `python scripts/generate_sim_inventory.py --check` (or regenerated inventory)
- [ ] manually tested key endpoint paths
- [ ] updated docs/config examples if needed
- [ ] no new claim contradicts `SECURITY_LIMITATIONS.md`

For trust-plane changes (permits, receipts, metering, idempotency, audit, or
the governed MCP path), also run `make trust-release-gate` and paste the
relevant proof output below. See [`docs/PROOF_MATRIX.md`](../docs/PROOF_MATRIX.md).

## Verification

- [ ] I ran the changed code (tests, linters, or a live run) — not just wrote it

Replace this line with the commands you ran and what they printed.

<!-- Paste real output: test pass/fail counts, linter results, exit codes,
or links to the CI run / artifacts. The pr_verification CI job runs
scripts/check_pr_verification.py against this section: a missing, empty,
or placeholder-only Verification section fails the PR. See
docs/correction-to-check-rules.md (Phase 3, FR10). -->

## Risk

- [ ] low
- [ ] medium
- [ ] high

Notes on migration, rollout, or rollback concerns:
