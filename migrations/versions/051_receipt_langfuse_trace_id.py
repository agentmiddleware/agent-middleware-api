"""Add the Langfuse trace link to receipts.

The column is nullable and sits outside the signed receipt payload, so
existing receipt signatures continue to verify over their original payloads.
New receipts written while Langfuse tracing is configured carry the trace id
of the invoke that produced them; receipts written with tracing off (and
every receipt predating this migration) leave it NULL.

Revision ID: 051_receipt_langfuse_trace_id
Revises: 050_demo_key_first_used
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "051_receipt_langfuse_trace_id"
down_revision: Union[str, None] = "050_demo_key_first_used"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("receipts") as batch_op:
        batch_op.add_column(
            sa.Column("langfuse_trace_id", sa.String(length=64), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("receipts") as batch_op:
        batch_op.drop_column("langfuse_trace_id")
