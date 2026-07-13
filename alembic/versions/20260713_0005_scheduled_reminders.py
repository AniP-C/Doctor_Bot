"""Scheduled reminders — the generic future-send engine.

Session 7 of docs/BUILD_SESSIONS.md. Same fail-closed RLS as 0001-0004.

Revision ID: 0005
Revises: 0004
Create Date: 2026-07-13
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

JSON_PAYLOAD = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

REMINDER_KIND = sa.Enum(
    "appointment", "medicine", "follow_up", "broadcast",
    name="reminder_kind", native_enum=False,
    create_constraint=True, validate_strings=True,
)
REMINDER_STATUS = sa.Enum(
    "pending", "sent", "failed", "cancelled",
    name="reminder_status", native_enum=False,
    create_constraint=True, validate_strings=True,
)


def upgrade() -> None:
    op.create_table(
        "scheduled_reminders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("kind", REMINDER_KIND, nullable=False),
        sa.Column("payload", JSON_PAYLOAD, nullable=False),
        sa.Column("send_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", REMINDER_STATUS, nullable=False),
        sa.Column("ref_id", sa.Uuid(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_scheduled_reminders_status_send_at", "scheduled_reminders", ["status", "send_at"]
    )
    op.create_index(
        "ix_scheduled_reminders_clinic_patient", "scheduled_reminders", ["clinic_id", "patient_id"]
    )
    op.create_index("ix_scheduled_reminders_ref", "scheduled_reminders", ["ref_id"])

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("ALTER TABLE scheduled_reminders ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE scheduled_reminders FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON scheduled_reminders
        USING (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        """
    )


def downgrade() -> None:
    op.drop_table("scheduled_reminders")
