"""Per-clinic WhatsApp credentials + clinic Google Maps link.

Two additive, backward-compatible changes:

1. clinics.meta_phone_number_id / clinics.meta_access_token — per-clinic Meta
   WhatsApp Cloud API credentials. When set, that clinic's replies, reminders,
   and staff sends go out from ITS OWN WhatsApp number; when NULL (the default,
   and every existing clinic), the clinic falls back to the shared number in
   .env exactly as before. This is what makes each clinic a real independent
   WhatsApp tenant instead of all clinics sharing one number.
   (App secret + verify token stay global: all numbers are expected under one
   Meta app / one webhook. Access token is stored here like every other secret
   in this POC — plaintext, same as .env; never returned by the API.)

2. clinic_profiles.maps_url — a Google Maps link for the clinic, shown to
   patients (with the address) when they ask for directions/location. Address
   text already lives on clinic_profiles.address.

Nullable everywhere, so this migration is a no-op for existing rows.

Revision ID: 0015
Revises: 0014
Create Date: 2026-07-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "clinics",
        sa.Column("meta_phone_number_id", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "clinics",
        sa.Column("meta_access_token", sa.Text(), nullable=True),
    )
    op.add_column(
        "clinic_profiles",
        sa.Column("maps_url", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("clinic_profiles", "maps_url")
    op.drop_column("clinics", "meta_access_token")
    op.drop_column("clinics", "meta_phone_number_id")
