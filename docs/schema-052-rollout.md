# Schema 052: API key usage events

Migration `052_api_key_usage_events` revises `051_receipt_langfuse_trace_id`. It
adds the metadata-only `api_key_usage_events` table, an index on `(key_id,
created_at)`, and the read-only `api_key_usage_daily` view. It changes no
existing rows. Usage before 052 is not backfilled; `api_keys.use_count` is a
bounded-key budget counter, not a historical call total.

## Compatibility release

Production boot requires the database revision to match the packaged Alembic
head. A 051-packaged image cannot restart after 052 is applied. Before applying
052, qualify a 052-compatible image and a recovery artifact against a
disposable PostgreSQL upgrade from 051. Verify the event insert, the daily
view, the admin-only read route, and enforced RLS with the intended runtime
role. Record the exact image SHA, database revision, and private parity result.
These release checks are required and have not been run in this worktree.

The new event writer is best effort: an insert failure leaves a reporting gap
without failing the API request. The view contains only events recorded after
the migration. The table's PostgreSQL policy allows only explicitly scoped
admin transactions when RLS is enforced; the application exposes the view
through a bootstrap-admin-only route.

## Rollback boundary

Do not deploy a 051-packaged image against schema 052. Use a qualified
052-compatible recovery image while retaining the database at 052. Alembic
downgrade to 051 drops the view and table, permanently discarding every usage
event recorded since 052. It is a data-loss operation, not an application
rollback; never perform it while the API serves traffic.
