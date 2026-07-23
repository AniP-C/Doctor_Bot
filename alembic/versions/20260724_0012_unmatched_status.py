"""Unmatched-message (Review queue / "Unanswered questions") status.

Adds unmatched_messages.status (open/handled), mirroring reception_requests.
Without this, a reply in the Review queue never removed the item from the
list — staff replied, the queue looked identical, and there was no way to
tell "handled" from "still needs attention". Existing rows default to 'open'.

Revision ID: 0012
Revises: 0011
Create Date: 2026-07-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "unmatched_messages",
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
    )
    # batch_alter_table so SQLite (no ALTER-ADD-CONSTRAINT) rebuilds the table;
    # a plain ADD CONSTRAINT on Postgres. Same pattern as migration 0009.
    with op.batch_alter_table("unmatched_messages") as batch:
        batch.create_check_constraint(
            "ck_unmatched_status", "status IN ('open', 'handled')"
        )
    op.create_index(
        "ix_unmatched_messages_clinic_status", "unmatched_messages", ["clinic_id", "status"]
    )


def downgrade() -> None:
    op.drop_index("ix_unmatched_messages_clinic_status", table_name="unmatched_messages")
    with op.batch_alter_table("unmatched_messages") as batch:
        batch.drop_constraint("ck_unmatched_status", type_="check")
    op.drop_column("unmatched_messages", "status")
