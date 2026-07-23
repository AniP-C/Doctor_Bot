"""Report-template delivery + two-step Google Review flow.

Three additions, both driven by the same problem: WhatsApp's 24-hour reply
window blocks free-form business-initiated sends, and this app previously had
no way to reach a patient once it closed.

1. pending_report_deliveries — when a report is uploaded and the window is
   closed, we send an approved WhatsApp Utility Template instead (see
   REPORT_TEMPLATE_NAME in app/config.py) with a "Send Report Here" quick-
   reply button. Tapping it reopens the window; this row remembers which
   file to deliver at that moment (deliverable even with no file — a plain
   doorbell notice).

2. review_requests + reminder_kind widened with 'review_request' — 3 hours
   after a visit is marked complete, a two-step "how was your visit?" flow
   fires (kind=review_request rides the existing reminder engine). If the
   window is closed at that moment we do NOT force a template send (per
   product decision — a review ask isn't worth a paid template) and instead
   leave it for staff to trigger by hand from the dashboard once the patient
   messages again; this table tracks that lifecycle.

3. clinic_profiles.google_review_url — the link sent on a positive step to
   step 2. Nullable; a positive-review tap logs a warning and skips the link
   until an operator sets it (scripts/set_google_review_url.py).

Same fail-closed Postgres RLS as prior tenant tables (0009, 0007); dormant on
SQLite. reminder_kind's CHECK constraint needs batch mode on SQLite — same
pattern as migration 0009.

Revision ID: 0013
Revises: 0012
Create Date: 2026-07-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

_OLD_REMINDER_KIND_CK = "kind IN ('appointment', 'medicine', 'follow_up', 'broadcast')"
_NEW_REMINDER_KIND_CK = (
    "kind IN ('appointment', 'medicine', 'follow_up', 'broadcast', 'review_request')"
)

_NEW_TENANT_TABLES = ("pending_report_deliveries", "review_requests")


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
    op.add_column(
        "clinic_profiles", sa.Column("google_review_url", sa.Text(), nullable=True)
    )

    op.create_table(
        "pending_report_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        # Nullable: a template can be sent even for a text-only "ready" notice
        # with no file attached.
        sa.Column("stored_filename", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered')", name="ck_pending_report_status"
        ),
    )
    op.create_index(
        "ix_pending_report_deliveries_clinic_patient_status",
        "pending_report_deliveries", ["clinic_id", "patient_id", "status"],
    )

    op.create_table(
        "review_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("appointment_id", sa.Uuid(), sa.ForeignKey("appointments.id"), nullable=False),
        sa.Column(
            "status", sa.String(length=20), nullable=False, server_default="scheduled"
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("step1_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('scheduled', 'step1_sent', 'positive', 'negative', "
            "'awaiting_staff', 'skipped')",
            name="ck_review_request_status",
        ),
    )
    op.create_index(
        "ix_review_requests_clinic_patient", "review_requests", ["clinic_id", "patient_id"]
    )
    op.create_index(
        "ix_review_requests_clinic_status", "review_requests", ["clinic_id", "status"]
    )

    # Constraint name matches the Enum's own name= (SQLAlchemy's non-native-
    # enum CHECK naming), not a ck_<table>_<col> convention — confirmed by
    # introspecting the table as originally created in migration 0005.
    with op.batch_alter_table("scheduled_reminders") as batch:
        batch.drop_constraint("reminder_kind", type_="check")
        batch.create_check_constraint("reminder_kind", _NEW_REMINDER_KIND_CK)

    if op.get_bind().dialect.name != "postgresql":
        return  # SQLite (unit tests): no RLS — see migration 0001.
    for table in _NEW_TENANT_TABLES:
        _enable_rls(table)


def downgrade() -> None:
    with op.batch_alter_table("scheduled_reminders") as batch:
        batch.drop_constraint("reminder_kind", type_="check")
        batch.create_check_constraint("reminder_kind", _OLD_REMINDER_KIND_CK)
    op.drop_table("review_requests")
    op.drop_table("pending_report_deliveries")
    op.drop_column("clinic_profiles", "google_review_url")
