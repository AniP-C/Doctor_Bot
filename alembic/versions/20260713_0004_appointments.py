"""Appointments table.

Session 6 of docs/BUILD_SESSIONS.md. Same fail-closed RLS as 0001-0003.

Revision ID: 0004
Revises: 0003
Create Date: 2026-07-13
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

APPOINTMENT_STATUS = sa.Enum(
    "booked",
    "rescheduled",
    "cancelled",
    "completed",
    name="appointment_status",
    native_enum=False,
    create_constraint=True,
    validate_strings=True,
)


def upgrade() -> None:
    op.create_table(
        "appointments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("slot_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("slot_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", APPOINTMENT_STATUS, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_appointments_clinic_patient", "appointments", ["clinic_id", "patient_id"])
    op.create_index("ix_appointments_clinic_slot", "appointments", ["clinic_id", "slot_start"])

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("ALTER TABLE appointments ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE appointments FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON appointments
        USING (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        """
    )


def downgrade() -> None:
    op.drop_table("appointments")
