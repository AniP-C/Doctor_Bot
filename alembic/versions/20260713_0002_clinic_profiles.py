"""Clinic profile: timings/address/services for static Q&A.

Session 4 of docs/BUILD_SESSIONS.md. One row per clinic (PK = clinic_id),
under the same fail-closed RLS policy as the other tenant tables — the
profile is only ever read inside a tenant_session.

Revision ID: 0002
Revises: 0001
Create Date: 2026-07-13
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# Keep in sync with app/models/base.py.
JSON_PAYLOAD = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "clinic_profiles",
        sa.Column(
            "clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), primary_key=True
        ),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("timings", JSON_PAYLOAD, nullable=True),
        sa.Column("services", JSON_PAYLOAD, nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    if op.get_bind().dialect.name != "postgresql":
        return  # SQLite (unit tests): no RLS — see migration 0001.

    # Same fail-closed tenant policy as migration 0001; the PK column IS the
    # tenant key here.
    op.execute("ALTER TABLE clinic_profiles ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE clinic_profiles FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON clinic_profiles
        USING (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
        """
    )


def downgrade() -> None:
    op.drop_table("clinic_profiles")
