"""Persistence foundations: clinics, patients, consent, audit + RLS.

Session 1 of docs/BUILD_SESSIONS.md. Creates the tenant/consent/audit
backbone and, on Postgres, enables row-level security on every table that
holds patient data. On SQLite (unit tests) the RLS block is skipped — SQLite
has no RLS; tests rely on repository-layer clinic_id scoping instead.

Revision ID: 0001
Revises:
Create Date: 2026-07-13
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Tables under RLS. `clinics` is deliberately NOT here: it's the tenant
# registry (no patient data) and must be readable before a tenant context
# exists — the webhook looks up "which clinic owns this inbound number?"
# first, then sets the tenant variable. See docs/architecture.md.
TENANT_TABLES = ("patients", "consent_records", "audit_log_entries")

# JSON on SQLite, JSONB on Postgres — keep in sync with app/models/base.py.
JSON_PAYLOAD = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

# Keep in sync with app/models/consent.py (VARCHAR + CHECK, not native enum).
CONSENT_TYPE = sa.Enum(
    "service",
    "marketing",
    name="consent_type",
    native_enum=False,
    create_constraint=True,
    validate_strings=True,
)


def upgrade() -> None:
    op.create_table(
        "clinics",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("whatsapp_number", sa.String(length=32), nullable=False, unique=True),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "patients",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("phone_e164", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("preferred_language", sa.String(length=16), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=True),
        sa.Column("campaign", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("clinic_id", "phone_e164", name="uq_patients_clinic_phone"),
    )
    op.create_index("ix_patients_clinic_id", "patients", ["clinic_id"])

    op.create_table(
        "consent_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("consent_type", CONSENT_TYPE, nullable=False),
        sa.Column(
            "granted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("raw_context", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_consent_records_clinic_patient",
        "consent_records",
        ["clinic_id", "patient_id"],
    )

    op.create_table(
        "audit_log_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("clinic_id", sa.Uuid(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.id"), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload", JSON_PAYLOAD, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_audit_log_entries_event_type", "audit_log_entries", ["event_type"])
    op.create_index(
        "ix_audit_log_entries_clinic_created",
        "audit_log_entries",
        ["clinic_id", "created_at"],
    )

    _enable_row_level_security()


def _enable_row_level_security() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    for table in TENANT_TABLES:
        # FORCE makes the policy apply even to the table owner — in dev the
        # app connects as the owner, and RLS must still bite there.
        # (Superusers and roles with BYPASSRLS always bypass; the app must
        # never run as one. See docs/architecture.md.)
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        # Two-arg current_setting(name, missing_ok=true) returns NULL when the
        # tenant variable is unset; NULL = nothing matches → fail CLOSED:
        # a session that forgot to set the tenant reads and writes zero rows.
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
            USING (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
            WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
            """
        )


def downgrade() -> None:
    # Dropping a table drops its policies with it.
    op.drop_table("audit_log_entries")
    op.drop_table("consent_records")
    op.drop_table("patients")
    op.drop_table("clinics")
