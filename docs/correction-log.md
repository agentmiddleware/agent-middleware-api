# Correction log

One row per correction of an agent that could recur. When a correction
repeats, it becomes a candidate for a deterministic check (see
`docs/correction-to-check-rules.md`) instead of another line of prose.
Append new rows in the same PR that fixes a repeated mistake.

| Date | What was wrong | Correction given | Repeated? | Deterministic check |
| --- | --- | --- | --- | --- |
| 2026-12-12 | Permit kit minted/scoped/verified by literal tool name (`partner.echo`); the staging registry knows tools only by registry public ID (`finance.e89d...`), so handoffs were rejected | Map to registry public ID for mint bodies, scopes, invoke names, receipt-claim checks | Yes — twice in one day | Rule 2: `scripts/check_literal_tool_names.py` (report-only) |
| (standing) | Risk of `delivery_uncertain` being auto-redispatched after an ambiguous post-dispatch outcome | Ambiguous outcome becomes a receipted `delivery_uncertain` state, never an automatic redispatch; reconciliation is external and authoritative | Guarded by tests (103 references in `tests/`) | Invariant tests; any new dispatch path adds its no-redispatch test in the same PR |
| (standing) | Risk of denied calls being charged, or provably-undispatched calls not refunded | Denied calls never charged; undispatched refunded — part of the exactly-once debit binding | Guarded by invariant tests | Invariant test per new billing path |
| 2026-12 | Version-drift baseline went stale and flagged rotation redeploys as drift | Refresh baseline on rotation; distinguish redeploy from drift | Yes — recurring false alarms | Candidate: rotation-aware drift check script (not yet built) |
| (standing) | Agents copy the codebase's established broad-catch pattern (`except Exception`, silent `except: pass`) | Narrow to the expected exception, or log/re-raise with context; never swallow silently | Yes — 182 broad catches, 41 silent handlers at baseline | Rule 1: Ruff BLE001 + S110 + S112 (report-only) |
| (standing) | `# type: ignore` without an error code suppresses the checker without saying what was suppressed | Always carry the code, e.g. `# type: ignore[attr-defined]`, or fix the typing | No — baseline already clean (0 uncoded) | Rule 3: Ruff PGH003 + mypy ignore-without-code (report-only guard) |
| 2026-12-14 | New tracing code (PR #874) repeated the silent-swallow pattern in `noqa`-compliant form: `invoke_trace_scope()` in `app/services/langfuse_tracing.py` caught `except Exception`, set the trace id to `None`, and logged nothing — the only handler in its file whose siblings both log a warning | A `noqa`'d broad catch must still log or re-raise with context; the `noqa` reason explains the boundary, it does not replace the log. Warning log added in PR #874 | Yes — repeats the standing "never swallow silently" correction above; graduated Rule 1 cannot flag it because the `noqa` makes the handler compliant | Candidate (report-only, not graduated): a BLE001-`noqa` handler must log or re-raise |
