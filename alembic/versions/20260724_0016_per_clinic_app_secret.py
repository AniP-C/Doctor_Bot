"""Per-clinic Meta app secret + verify token (separate-Meta-app support).

Extends per-clinic WhatsApp (migration 0015) so a clinic whose number lives
under its OWN Meta app — not just its own phone number under the shared app —
works end-to-end:

- meta_app_secret: verifies that clinic's INBOUND webhook signatures. Meta signs
  each app's webhooks with that app's App Secret; the single webhook now picks
  the right secret per clinic (by the number the message was sent to) instead of
  one global secret.
- meta_verify_token: lets a clinic's app use its own GET-handshake verify token
  (optional — a clinic can reuse the global one).

Both nullable → clinics fall back to the global .env values, so existing
single-app setups are unchanged.

Revision ID: 0016
Revises: 0015
Create Date: 2026-07-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("clinics", sa.Column("meta_app_secret", sa.Text(), nullable=True))
    op.add_column(
        "clinics", sa.Column("meta_verify_token", sa.String(length=128), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("clinics", "meta_verify_token")
    op.drop_column("clinics", "meta_app_secret")
