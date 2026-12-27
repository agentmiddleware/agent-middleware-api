"""Create the key_lifecycle_receipts table.

Signed receipts for API-key lifecycle actions (create, rotate, revoke,
emergency-revoke). Invocation receipts cannot hold these actions: the
``receipts`` table's ``permit_id`` is a required foreign key and a key
action has no permit. This table is the lifecycle actions' own store,
signed through the same signing-key service; the signed payload carries
``kind: key_lifecycle``. Written only while the
``KEY_LIFECYCLE_RECEIPTS_ENABLED`` setting is on.

Revision ID: 052_key_lifecycle_receipts
Revises: 051_receipt_langfuse_trace_id
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "052_key_lifecycle_receipts"
down_revision: Union[str, None] = "051_receipt_langfuse_trace_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "key_lifecycle_receipts",
        sa.Column("receipt_id", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("wallet_id", sa.String(length=50), nullable=False),
        sa.Column("key_id", sa.String(length=50), nullable=True),
        sa.Column("actor_key_id", sa.String(length=50), nullable=True),
        sa.Column("actor_source", sa.String(length=32), nullable=True),
        sa.Column("parameters_json", sa.String(), nullable=True),
        sa.Column("audit_event_id", sa.String(length=50), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("signature", sa.String(), nullable=False),
        sa.Column("signature_key_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["audit_event_id"], ["control_plane_audit_events.event_id"]
        ),
        sa.ForeignKeyConstraint(["signature_key_id"], ["signing_keys.key_id"]),
        sa.ForeignKeyConstraint(["wallet_id"], ["wallets.wallet_id"]),
        sa.PrimaryKeyConstraint("receipt_id"),
    )
    op.create_index(
        "ix_key_lifecycle_receipts_action", "key_lifecycle_receipts", ["action"]
    )
    op.create_index(
        "ix_key_lifecycle_receipts_wallet_id",
        "key_lifecycle_receipts",
        ["wallet_id"],
    )
    op.create_index(
        "ix_key_lifecycle_receipts_key_id", "key_lifecycle_receipts", ["key_id"]
    )
    op.create_index(
        "ix_key_lifecycle_receipts_audit_event_id",
        "key_lifecycle_receipts",
        ["audit_event_id"],
    )
    op.create_index(
        "ix_key_lifecycle_receipts_created_at",
        "key_lifecycle_receipts",
        ["created_at"],
    )
    op.create_index(
        "ix_key_lifecycle_receipts_signature_key_id",
        "key_lifecycle_receipts",
        ["signature_key_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_key_lifecycle_receipts_signature_key_id",
        table_name="key_lifecycle_receipts",
    )
    op.drop_index(
        "ix_key_lifecycle_receipts_created_at",
        table_name="key_lifecycle_receipts",
    )
    op.drop_index(
        "ix_key_lifecycle_receipts_audit_event_id",
        table_name="key_lifecycle_receipts",
    )
    op.drop_index(
        "ix_key_lifecycle_receipts_key_id", table_name="key_lifecycle_receipts"
    )
    op.drop_index(
        "ix_key_lifecycle_receipts_wallet_id",
        table_name="key_lifecycle_receipts",
    )
    op.drop_index(
        "ix_key_lifecycle_receipts_action", table_name="key_lifecycle_receipts"
    )
    op.drop_table("key_lifecycle_receipts")
