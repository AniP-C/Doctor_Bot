"""Medicine-reminder UI upgrade + patient history (Session 9 improvement pass).

- patients.age (nullable) — dashboard-editable basic info.
- medicine_regimens.dose → nullable (clinics dropped the mandatory mg field).
- clinic_instruction_hints — reusable per-clinic instruction chips.
- adherence_checkins — post-dose "did you take it?" tracking.
- prescriptions, follow_ups — patient-history records (optional attachments).

Same fail-closed Postgres RLS as 0001-0006; dormant on SQLite.

Revision ID: 0007
Revises: 0006
Create Date: 2026-07-21
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_NEW_TENANT_TABLES = (
    "clinic_instruction_hints",
    "adherence_checkins",
    "prescriptions",
    "follow_ups",
)


def _enable_rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {table}
        USING (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        """
    )


def upgrade() -> None:
    op.add_column("patients", sa.Column("age", sa.Integer(), nullable=True))

    # dose becomes optional. batch_alter_table so SQLite (no ALTER COLUMN)
    # rebuilds the table; a no-op ALTER on Postgres.
    with op.batch_alter_table("medicine_regimens") as batch:
        batch.alter_column("dose", existing_type=sa.String(length=64), nullable=True)

    op.create_table(
        "clinic_instruction_hints",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("text", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("clinic_id", "text", name="uq_instruction_hint_clinic_text"),
    )
    op.create_index(
        "ix_instruction_hints_clinic", "clinic_instruction_hints", ["clinic_id"]
    )

    op.create_table(
        "adherence_checkins",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column(
            "regimen_id", sa.Uuid(), sa.ForeignKey("medicine_regimens.id"), nullable=False
        ),
        sa.Column("dose_reminder_id", sa.Uuid(), nullable=False),
        sa.Column("checkin_reminder_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="awaiting"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('awaiting', 'confirmed', 'no_response')",
            name="ck_adherence_status",
        ),
    )
    op.create_index("ix_adherence_clinic_patient", "adherence_checkins", ["clinic_id", "patient_id"])
    op.create_index("ix_adherence_status", "adherence_checkins", ["status"])
    op.create_index("ix_adherence_regimen", "adherence_checkins", ["regimen_id"])

    op.create_table(
        "prescriptions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("attachment_path", sa.String(length=200), nullable=True),
        sa.Column("entered_by", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_prescriptions_clinic_patient", "prescriptions", ["clinic_id", "patient_id"])

    op.create_table(
        "follow_ups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("entered_by", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("status IN ('open', 'done')", name="ck_follow_up_status"),
    )
    op.create_index("ix_follow_ups_clinic_patient", "follow_ups", ["clinic_id", "patient_id"])

    if op.get_bind().dialect.name != "postgresql":
        return
    for table in _NEW_TENANT_TABLES:
        _enable_rls(table)


def downgrade() -> None:
    op.drop_table("follow_ups")
    op.drop_table("prescriptions")
    op.drop_table("adherence_checkins")
    op.drop_table("clinic_instruction_hints")
    with op.batch_alter_table("medicine_regimens") as batch:
        batch.alter_column("dose", existing_type=sa.String(length=64), nullable=False)
    op.drop_column("patients", "age")
