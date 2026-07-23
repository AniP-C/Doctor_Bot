"""Adherence 'skipped' status + reception request inbox.

Two changes for the patient-flow improvement pass:

1. adherence_checkins.status gains 'skipped' — the one-tap medicine buttons let
   a patient say "Skipped" as well as "Taken", so we record an explicit skip
   (distinct from the passive 'no_response' silence).

2. reception_requests — the staff-visible inbox for "Talk to reception" messages.
   Modeled on unmatched_messages: it holds RAW patient text, so it lives OUTSIDE
   the immutable audit log and is retention-deletable. Same fail-closed Postgres
   RLS as the other tenant tables; dormant on SQLite.

Revision ID: 0009
Revises: 0008
Create Date: 2026-07-23
"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_OLD_ADHERENCE_CK = "status IN ('awaiting', 'confirmed', 'no_response')"
_NEW_ADHERENCE_CK = "status IN ('awaiting', 'confirmed', 'no_response', 'skipped')"


def upgrade() -> None:
    # 1) widen the adherence status CHECK. batch_alter_table rebuilds the table
    # on SQLite (no ALTER CONSTRAINT); a drop+add on Postgres.
    with op.batch_alter_table("adherence_checkins") as batch:
        batch.drop_constraint("ck_adherence_status", type_="check")
        batch.create_check_constraint("ck_adherence_status", _NEW_ADHERENCE_CK)

    # 2) reception inbox.
    op.create_table(
        "reception_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("message_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('open', 'handled')", name="ck_reception_status"
        ),
    )
    op.create_index(
        "ix_reception_requests_clinic_status",
        "reception_requests",
        ["clinic_id", "status"],
    )

    if op.get_bind().dialect.name != "postgresql":
        return  # SQLite (unit tests): no RLS — see migration 0001.
    op.execute("ALTER TABLE reception_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE reception_requests FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON reception_requests
        USING (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        """
    )


def downgrade() -> None:
    op.drop_table("reception_requests")
    with op.batch_alter_table("adherence_checkins") as batch:
        batch.drop_constraint("ck_adherence_status", type_="check")
        batch.create_check_constraint("ck_adherence_status", _OLD_ADHERENCE_CK)
