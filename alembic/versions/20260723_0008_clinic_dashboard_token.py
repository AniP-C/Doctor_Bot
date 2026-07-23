"""Per-clinic dashboard token (multi-clinic isolation pass).

Adds clinics.dashboard_token: a per-clinic bearer token that scopes the staff
dashboard to that ONE clinic. The shared INTERNAL_API_TOKEN stays the admin
token (all clinics). Nullable — existing clinics have none until an operator
runs scripts/set_clinic_token.py. Uniqueness via a unique INDEX (SQLite can't
add a UNIQUE column inline, and a unique index allows many NULLs on both
dialects).

`clinics` is the tenant registry and carries NO RLS (it must be readable before
tenant context exists — see migration 0001) — so nothing to gate here.

Revision ID: 0008
Revises: 0007
Create Date: 2026-07-23
"""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("clinics", sa.Column("dashboard_token", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_clinics_dashboard_token", "clinics", ["dashboard_token"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_clinics_dashboard_token", table_name="clinics")
    op.drop_column("clinics", "dashboard_token")
