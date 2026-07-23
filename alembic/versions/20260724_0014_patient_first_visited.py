"""Patient first-visited timestamp (Patients-tab flow pass).

Adds patients.first_visited_at: stamped the first time staff mark one of the
patient's appointments "visited" on the dashboard. This is what separates the
two staff views the clinic actually thinks in:

- Appointments tab: everyone with an upcoming booking — including people who
  only booked over WhatsApp and have never walked in.
- Patients tab: people who have actually visited the clinic (or were
  pre-registered by reception with "+ Add patient", source='manual').

Backfill: patients who already have a completed appointment get their earliest
completed slot as first_visited_at, so existing "visited" patients don't
vanish from the Patients tab when the filter lands.

Revision ID: 0014
Revises: 0013
Create Date: 2026-07-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "patients",
        sa.Column("first_visited_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Portable correlated-subquery backfill (works on SQLite and Postgres).
    op.execute(
        """
        UPDATE patients SET first_visited_at = (
            SELECT MIN(a.slot_start) FROM appointments a
            WHERE a.patient_id = patients.id AND a.status = 'completed'
        )
        WHERE EXISTS (
            SELECT 1 FROM appointments a
            WHERE a.patient_id = patients.id AND a.status = 'completed'
        )
        """
    )


def downgrade() -> None:
    op.drop_column("patients", "first_visited_at")
