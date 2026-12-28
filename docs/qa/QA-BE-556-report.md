# QA-BE-556: Backend QA charter evidence report

- Issue: [#556](https://github.com/agentmiddleware/agent-middleware-api/issues/556)
- Suite: `tests/test_qa_be_556_charter.py`
- Executed: 2026-12-28 on Python 3.12, SQLite, and a disposable local PostgreSQL 16.16
- Scope: tests and evidence only. No application code was changed.

Known deviations from the charter are strict `xfail` tests that name the
candidate finding below. The suite stays green while a finding is open and
turns red once it is fixed, which forces the `xfail` to be removed.

## Commands and output

```text
$ uvx ruff@0.9.0 check .
All checks passed!

$ uvx ruff@0.9.0 format --check .
826 files already formatted

# Unit mode, as the main CI test job runs it
$ .venv/bin/pytest tests/test_qa_be_556_charter.py -q --tb=short
41 passed, 15 skipped, 6 xfailed, 3 warnings in 26.34s

# With a disposable local Postgres; the role needs CREATEDB
$ TEST_POSTGRES_URL=postgresql+asyncpg://<user>:<password>@127.0.0.1:5432/<db> \
    .venv/bin/pytest tests/test_qa_be_556_charter.py -v --tb=short -rxXs
============ 49 passed, 13 xfailed, 3 warnings in 75.95s (0:01:15) =============

# Show the failures behind the known-defect xfails
$ TEST_POSTGRES_URL=... .venv/bin/pytest tests/test_qa_be_556_charter.py --runxfail --tb=line \
    -k "nul_byte or return_401 or logged_with_request or retryable_503 or logged_correlation or billing_errors"
E   AssertionError: Internal Server Error        (x3, TC-BE-001 NUL byte)
E   assert 403 == 401                            (TC-BE-004)
E   assert False                                 (TC-BE-004 request ID log)
E   AssertionError: Internal Server Error        (x3, TC-BE-006 faults)
E   AssertionError: assert False                 (TC-BE-008 REST 500 content type)
E   httpx.HTTPStatusError: Client error '403 Forbidden' ...  (TC-BE-009 get_wallet)

$ DATABASE_URL=postgresql+asyncpg://.../<empty-db> .venv/bin/alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade 050_demo_key_first_used -> 051_receipt_langfuse_trace_id, Add the Langfuse trace link to receipts.

$ DATABASE_URL=postgresql+asyncpg://.../<same-db> .venv/bin/alembic check
FAILED: New upgrade operations detected: [[('modify_type', None, 'agent_comms_messages', 'body_json', ..., TEXT(), AutoString())], ...
(exit 255, 61 operations)
```

Postgres-only tests create and drop their own `qa_be_556_<hex>` databases on
the `TEST_POSTGRES_URL` server. They skip when that variable is unset or the
role cannot create databases. The `postgres_trust` CI job does not run this
module, so those 15 tests currently run only when invoked locally.

## Charter log

| Date | TC-ID | Result | Evidence | Notes |
|---|---|---|---|---|
| 2026-12-28 | TC-BE-001 | FAIL | `test_tc_be_001_*`: 21 passed, 3 xfailed | BUG-AMA-001: a NUL byte in a verification identifier returns 500 on Postgres. Valid permit, receipt, and audit-chain verifications return 200 with every schema field, typed values, and the expected ID, hash, and signature structure. 13 schema-invalid bodies return 422 with the validation shape. Bodies over `MAX_REQUEST_BODY_BYTES` return 413. |
| 2026-12-28 | TC-BE-002 | PASS | `test_tc_be_002_*`: 7 passed | Replay returns an identical body with one tool call, idempotency record, receipt, and debit. A changed payload returns 409 `idempotency_key_reused`. Ten parallel duplicates on SQLite and Postgres process once; the rest get 409 `idempotency_in_progress` or the same body. `MCP_UPSTREAM_DUPLICATE_GUARD` defaults to `log`, which dispatches a cross-key duplicate and logs "allowing in observe mode". `off` dispatches silently. `enforce` refuses with `duplicate_request_new_key`. |
| 2026-12-28 | TC-BE-003 | PASS | `test_tc_be_003_*`: 3 passed | Naive, UTC, +05:30, and -08:00 inputs normalize to the same naive UTC value through permit creation, ORM writes, audit filters, and raw SQL binds on Postgres. The raw asyncpg `DurableStateStore` keeps the caller's offset in its JSON payload, round-trips it unchanged, and stamps `app_state_kv.updated_at` in UTC. |
| 2026-12-28 | TC-BE-004 | FAIL | `test_tc_be_004_*`: 2 passed, 2 xfailed | BUG-AMA-002 and BUG-AMA-003. Issued keys work, and revoked or expired keys are refused on the next request. No propagation window is documented. Self-provisioning returns 404 when off, 403 in production or from a cross-origin browser, and 422 for an oversized budget or invalid `agent_id`. A minted key reaches only its own wallet. |
| 2026-12-28 | TC-BE-005 | FAIL | `test_tc_be_005_*`: 2 passed, 2 xfailed | BUG-AMA-004: `alembic check` reports drift. Upgrading an empty database and the `downgrade -1`/`upgrade` round trip pass on SQLite and Postgres. On Postgres every one of the 51 revisions is upgraded, downgraded one step, and upgraded again. |
| 2026-12-28 | TC-BE-006 | FAIL | `test_tc_be_006_*`: 5 passed, 3 xfailed | BUG-AMA-005: backend termination, a `pg_sleep` past `statement_timeout`, and pool exhaustion all return a plain-text 500. After each fault the same engine serves the next request, no pooled connection stays checked out, and no backend is left non-idle. |
| 2026-12-28 | TC-BE-007 | PASS | `test_tc_be_007_*`: 2 passed | Verification endpoints only read, so the writes are the operations they verify. 50 parallel permit creations on one wallet (25 distinct keys and 25 copies of one key) leave 26 permits and 26 idempotency records, all verifying, while a concurrent reader sees a monotonic count. A direct duplicate insert raises `IntegrityError`. On Postgres, 50 parallel invokes on one permit yield 50 receipts, 50 ledger entries, 50 spent credits, and a valid 50-event audit chain. |
| 2026-12-28 | TC-BE-008 | FAIL | `test_tc_be_008_*`: 3 passed, 2 xfailed | BUG-AMA-006 and BUG-AMA-008. Every core trust route plus the dev-key and demo-key routes was called anonymously and as admin with an invalid body. All 4xx bodies fit the `detail` envelope except `/.well-known/awi.json`, and none leaks a traceback. MCP internal errors carry a 32-hex `correlation_id` that also appears in the log. |
| 2026-12-28 | TC-BE-009 | FAIL | `test_tc_be_009_*`: 2 passed, 1 xfailed | BUG-AMA-007 and BUG-AMA-009. Both Python SDKs ran against a live uvicorn server on loopback, and their serialized requests validate against the server schemas. The `b2a_sdk` trust-loop methods raise `IdempotencyConflictError`, `AuthorizationError`, `AuthenticationError`, and `APIError` (500). |
| 2026-12-28 | TC-BE-010 | PASS | `test_tc_be_010_*`: 2 passed | With the database unreachable, `/health` stays 200 `healthy` and `/health/ready` returns 503 `not_ready` with `database` down. Readiness recovers once the database is back. `docker-compose.yml` and `.railway/railway.ts` both probe `/health`. |

## Candidate findings

These are listed for review. None has been filed.

| ID | Charter | Suggested severity | Finding |
|---|---|---|---|
| BUG-AMA-001 | TC-BE-001 | P1 | `POST /v1/permits/verify`, `/v1/receipts/verify`, and `/v1/audit/verify-chain` return 500 on Postgres when the identifier contains `\u0000`. The request schemas in `app/schemas/trust.py` accept any string, and asyncpg then raises `CharacterNotInRepertoireError: invalid byte sequence for encoding "UTF8": 0x00`. SQLite hides this. |
| BUG-AMA-002 | TC-BE-004 | P2 | Revoked and expired keys return 403 `invalid_api_key` from `app/core/auth.py`, while the charter expects 401. Access is still refused. `docs/hard-run-report-2026-08-12.md` already records the 401/403 split. |
| BUG-AMA-003 | TC-BE-004 | P2 | `app/core/auth.py` does not log rejected keys, and no middleware attaches a request ID to logs. |
| BUG-AMA-004 | TC-BE-005 | P1 | `alembic check` finds 61 differences on Postgres and 59 on SQLite. 47 are `TEXT` versus `AutoString` type changes. The rest include six indexes present only in migrations (such as `ix_ledger_entries_wallet_timestamp` and `ix_mcp_dispatch_attempts_duplicate_detection`), a missing foreign key on `control_plane_audit_events.signature_key_id`, nullability of `wallets.auto_refill_threshold` and `auto_refill_amount`, the retained `owner_key` columns, and on Postgres the `uq_idempotency_governed_mcp_identity` expression and the `kyc_verifications.stripe_session_id` unique constraint. An autogenerated revision would drop the indexes. |
| BUG-AMA-005 | TC-BE-006 | P1 | Database outage, statement timeout, and pool exhaustion surface as a plain-text 500 `Internal Server Error` with no `Retry-After`. `app/main.py` registers no database exception handler, and `app/db/database.py` sets no statement timeout. |
| BUG-AMA-006 | TC-BE-008 | P2 | An unhandled REST exception returns a plain-text 500 with no JSON body and no correlation ID. Only the MCP path in `app/routers/mcp.py` emits one. |
| BUG-AMA-007 | TC-BE-009 | P2 | Eleven `b2a_sdk` billing and legacy methods, including `get_wallet`, `charge`, `list_wallets`, and `prepare_top_up`, call `response.raise_for_status()` and raise `httpx.HTTPStatusError` instead of the SDK's typed errors. |
| BUG-AMA-008 | TC-BE-008 | P2 | `app/routers/awi.py` returns `str(e)` in 500 bodies for session creation, execution, representation, intervention, and task creation. AWI is a proof surface and is not mounted by default. |
| BUG-AMA-009 | TC-BE-009 | P3 | `awi_sdk/python/awi_sdk/client.py` has no typed errors and raises `httpx.HTTPStatusError` for every 4xx and 5xx. The suite pins this current behavior. |

## Observations

- Well-typed hostile identifiers (10,000 characters, unicode and emoji, SQL metacharacters, empty) are answered as verification results. Permit verification returns 200 `permit_not_found`. Receipt verification returns 403 to a wallet key and 200 `receipt_not_found` to an admin. Audit verification returns 403 to a wallet key, and an empty `wallet_id` falls back to the caller's own chain.
- `failure_lab/` models upstream MCP faults (`FaultMode`) and simulated process deaths (`CRASH_BOUNDARIES`). It has no database fault modes, so TC-BE-006 injects faults into the application's Postgres engine directly.
- The 413 body adds `max_request_body_bytes`, and the `trust_keys_unavailable` 503 in `app/routers/well_known.py` adds a top-level `error`.
- `/health` reports 503 only when a configured Redis is down, so orchestrators probing it do not see a database outage.

## Not tested

- `awi_sdk/typescript`, which CI does not run.
- Stopping the Postgres server process itself. TC-BE-006 terminates the request's backend connection and separately points the app at an unreachable server.
- Error responses from dormant and proof-surface routers, apart from the AWI case above.
- Staging and production, which were out of scope.

## Exit criteria from #556

All ten charters were executed. The migration round trip is green, and the
fault-injection suite is documented above. The criterion of zero open P0
charters is not met while TC-BE-001 and TC-BE-004 fail.
