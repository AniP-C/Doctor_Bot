"""Clinic active/inactive flag (admin clinic-management pass).

Adds clinics.is_active. "Removing" a clinic through the admin UI is a soft
delete: the webhook's tenant resolution and the reminder engine both skip
inactive clinics (an inactive clinic behaves exactly like an unregistered
WhatsApp number — inbound messages are dropped, no reminders send), but every
row belonging to it (patients, appointments, audit log, ...) stays intact and
reversible via reactivation. This mirrors the "no hard deletes of patient-
adjacent data" rule already followed for patients and the audit log.

Existing clinics default to active (true) so this migration is a no-op for
current behavior.

Revision ID: 0010
Revises: 0009
Create Date: 2026-07-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "clinics",
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
    )


def downgrade() -> None:
    op.drop_column("clinics", "is_active")
