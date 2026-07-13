"""Unmatched free-text review queue for the intent layer.

Session 5 of docs/BUILD_SESSIONS.md. Separate from the audit log on
purpose: raw patient text must be retention-managed (deletable), the audit
log is immutable and never holds bodies. Same fail-closed RLS as 0001/0002.

Revision ID: 0003
Revises: 0002
Create Date: 2026-07-13
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "unmatched_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("message_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_unmatched_messages_clinic_created",
        "unmatched_messages",
        ["clinic_id", "created_at"],
    )

    if op.get_bind().dialect.name != "postgresql":
        return  # SQLite (unit tests): no RLS — see migration 0001.

    op.execute("ALTER TABLE unmatched_messages ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE unmatched_messages FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON unmatched_messages
        USING (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        """
    )


def downgrade() -> None:
    op.drop_table("unmatched_messages")
