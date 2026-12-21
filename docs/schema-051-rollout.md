# Schema 051: Langfuse trace link on receipts

Migration `051_receipt_langfuse_trace_id` revises `050_demo_key_first_used`.
It is additive:

| Change | Detail |
| --- | --- |
| `receipts.langfuse_trace_id` | VARCHAR(64), nullable |

The column stores the Langfuse trace id of the governed invoke that produced
the receipt, so an operator holding a receipt can open its agent-side trace
(the trace already carried the receipt id in its metadata; this closes the
reverse direction). It is written only while Langfuse tracing is configured
(`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` all set);
receipts written with tracing off leave it NULL, as does every receipt
predating 051. No backfill is possible or attempted: pre-051 invokes emitted
no trace link that could be recovered.

The column is deliberately outside the signed receipt payload.
`ReceiptService` builds the signing and verification payloads from an explicit
field list that does not include `langfuse_trace_id`, so signatures on
receipts written before and after 051 verify byte-for-byte as before. The
trace id is linkage metadata, not evidence: a receipt's signature neither
covers nor depends on it.

## Compatibility release

Same rule as [schema-050-rollout.md](schema-050-rollout.md): boot refuses a
database revision that differs from the packaged head. Ship the image that
packages `051_receipt_langfuse_trace_id` and apply 051 together. The column is
in `REQUIRED_TRUST_COLUMNS["receipts"]`, so an image packaging 051 cannot
start against a database still at 050, and an image packaging 050 cannot
restart against a 051 database.

| Required record | Status |
| --- | --- |
| Schema 050 applied first per its own rollout gate | REQUIRED / UNVERIFIED |
| Target database revision and packaged head: `051_receipt_langfuse_trace_id`; private parity result | REQUIRED / UNVERIFIED |
| Rehearsal: 050 → 051 on disposable PostgreSQL; pre-existing receipt rows survive with `langfuse_trace_id IS NULL`; a traced invoke stores its trace id and the receipt still verifies | REQUIRED / UNVERIFIED |

## Rollback

Downgrade drops `langfuse_trace_id`. Recorded trace links are lost; the
traces themselves remain in Langfuse and still carry their receipt ids, so
the receipt → trace direction degrades to the pre-051 metadata search rather
than disappearing. A 050-packaged image cannot restart against a 051
database, so never downgrade a database that still serves traffic.
