"""Patient last-inbound-message timestamp (staff-clarity pass).

Adds patients.last_inbound_at, stamped on every inbound WhatsApp message
(first contact and every return visit). This is what lets the dashboard show
staff a real "can I message this patient right now?" answer instead of a
generic disclaimer: WhatsApp only allows free-form business replies within
24 hours of the patient's last message ("the reply window"); after that, a
send needs an approved message template. Without a stored timestamp, staff
had no way to know the window's state before attempting a send and hitting a
confusing failure.

Nullable — existing patients have none until their next inbound message.

Revision ID: 0011
Revises: 0010
Create Date: 2026-07-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "patients", sa.Column("last_inbound_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("patients", "last_inbound_at")
