"""Medicine regimens (structured receptionist entry).

Session 8 of docs/BUILD_SESSIONS.md. Same fail-closed RLS as 0001-0005.

Revision ID: 0006
Revises: 0005
Create Date: 2026-07-13
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

JSON_PAYLOAD = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "medicine_regimens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("medicine_name", sa.String(length=128), nullable=False),
        sa.Column("dose", sa.String(length=64), nullable=False),
        sa.Column("times", JSON_PAYLOAD, nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("entered_by", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_medicine_regimens_clinic_patient", "medicine_regimens", ["clinic_id", "patient_id"]
    )

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("ALTER TABLE medicine_regimens ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE medicine_regimens FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON medicine_regimens
        USING (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        """
    )


def downgrade() -> None:
    op.drop_table("medicine_regimens")
