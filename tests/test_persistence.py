"""Session 1 acceptance tests.

- Migrations run clean on a fresh DB (the fixture migrates a brand-new
  SQLite file via Alembic — the same migration chain Postgres runs).
- Clinic + Patient + ConsentRecord + AuditLogEntry round-trip, read back
  scoped by clinic_id.
- The audit log is append-only.

Row-level security is Postgres-only, so the RLS tests live in
TestPostgresRLS and run when TEST_POSTGRES_URL points at a THROWAWAY
Postgres database (e.g. the docker-compose one:
postgresql+psycopg://clinic:clinic@localhost:5432/clinic_bot).
They skip otherwise — repository-layer scoping is still covered on SQLite.
"""
import os
import uuid
from pathlib import Path

import pytest
import sqlalchemy.exc as sa_exc
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker

from app.db import tenant_session
from app.models import AuditLogEntry, Clinic, ConsentRecord, Patient
from app.repositories import audit, clinics, consents, patients

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TABLES = {"clinics", "patients", "consent_records", "audit_log_entries"}


def run_migrations(url: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")


@pytest.fixture()
def sqlite_url(tmp_path) -> str:
    return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture()
def session_factory(sqlite_url):
    """A fresh, fully-migrated database per test."""
    run_migrations(sqlite_url)
    engine = create_engine(sqlite_url)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def _seed_clinic(session, name: str, number: str) -> Clinic:
    return clinics.create_clinic(session, name=name, whatsapp_number=number)


def test_migrations_run_clean_on_fresh_db(sqlite_url):
    run_migrations(sqlite_url)
    engine = create_engine(sqlite_url)
    try:
        tables = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert EXPECTED_TABLES <= tables
    assert "alembic_version" in tables


def test_create_and_read_back_clinic_scoped(session_factory):
    phone = "+919812345678"

    with session_factory() as session:
        clinic_a = _seed_clinic(session, "Mehra Eye Clinic", "+14155238886")
        clinic_b = _seed_clinic(session, "Sharma Dental", "+14155238887")

        patient_a = patients.create_patient(
            session,
            clinic_id=clinic_a.id,
            phone_e164=phone,
            source="qr",
            campaign="reception",
        )
        # Same human, different clinic → a separate patient row.
        patient_b = patients.create_patient(
            session, clinic_id=clinic_b.id, phone_e164=phone
        )

        consents.record_consent(
            session,
            clinic_id=clinic_a.id,
            patient_id=patient_a.id,
            consent_type="service",
            channel="twilio",
            raw_context="Hi Dr Mehra [ref:qr-reception]",
        )

        audit.log_event(
            session,
            clinic_id=clinic_a.id,
            patient_id=patient_a.id,
            event_type="patient_created",
            payload={"source": "qr", "campaign": "reception"},
        )
        audit.log_event(
            session,
            clinic_id=clinic_b.id,
            patient_id=patient_b.id,
            event_type="patient_created",
        )
        session.commit()

    with session_factory() as session:
        # Patient lookups are clinic-scoped: same phone, different tenants.
        found_a = patients.get_patient_by_phone(
            session, clinic_id=clinic_a.id, phone_e164=phone
        )
        found_b = patients.get_patient_by_phone(
            session, clinic_id=clinic_b.id, phone_e164=phone
        )
        assert found_a is not None and found_a.id == patient_a.id
        assert found_b is not None and found_b.id == patient_b.id
        assert found_a.id != found_b.id
        assert found_a.source == "qr" and found_a.campaign == "reception"

        # Consent: active for clinic A's patient, absent for clinic B's.
        assert consents.has_active_consent(
            session,
            clinic_id=clinic_a.id,
            patient_id=patient_a.id,
            consent_type="service",
        )
        assert not consents.has_active_consent(
            session,
            clinic_id=clinic_b.id,
            patient_id=patient_b.id,
            consent_type="service",
        )
        # Marketing consent is a separate consent — never implied by service.
        assert not consents.has_active_consent(
            session,
            clinic_id=clinic_a.id,
            patient_id=patient_a.id,
            consent_type="marketing",
        )
        [record] = consents.list_consents(
            session, clinic_id=clinic_a.id, patient_id=patient_a.id
        )
        assert record.raw_context == "Hi Dr Mehra [ref:qr-reception]"
        assert record.granted_at is not None and record.revoked_at is None

        # Audit reads are clinic-scoped too.
        events_a = audit.list_events(session, clinic_id=clinic_a.id)
        assert [e.event_type for e in events_a] == ["patient_created"]
        assert events_a[0].payload == {"source": "qr", "campaign": "reception"}
        assert all(e.clinic_id == clinic_a.id for e in events_a)

        # Clinic resolution by inbound WhatsApp number (webhook entry point).
        resolved = clinics.get_clinic_by_whatsapp_number(session, "+14155238887")
        assert resolved is not None and resolved.id == clinic_b.id


def test_duplicate_patient_per_clinic_rejected(session_factory):
    with session_factory() as session:
        clinic = _seed_clinic(session, "Mehra Eye Clinic", "+14155238886")
        patients.create_patient(session, clinic_id=clinic.id, phone_e164="+911111111111")
        with pytest.raises(sa_exc.IntegrityError):
            patients.create_patient(
                session, clinic_id=clinic.id, phone_e164="+911111111111"
            )


def test_consent_type_is_validated(session_factory):
    with session_factory() as session:
        clinic = _seed_clinic(session, "Mehra Eye Clinic", "+14155238886")
        patient = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164="+911111111111"
        )
        with pytest.raises((sa_exc.StatementError, LookupError)):
            consents.record_consent(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                consent_type="spam",  # not a valid consent type
                channel="twilio",
            )


def test_audit_log_is_append_only(session_factory):
    with session_factory() as session:
        clinic = _seed_clinic(session, "Mehra Eye Clinic", "+14155238886")
        entry = audit.log_event(
            session, clinic_id=clinic.id, event_type="consent_granted"
        )
        session.commit()
        entry_id = entry.id

    with session_factory() as session:
        entry = session.get(AuditLogEntry, entry_id)
        entry.event_type = "tampered"
        with pytest.raises(RuntimeError, match="append-only"):
            session.flush()
        session.rollback()

    with session_factory() as session:
        entry = session.get(AuditLogEntry, entry_id)
        session.delete(entry)
        with pytest.raises(RuntimeError, match="append-only"):
            session.flush()
        session.rollback()

    with session_factory() as session:
        untouched = session.get(AuditLogEntry, entry_id)
        assert untouched.event_type == "consent_granted"


def test_tenant_session_commits_and_scopes(session_factory):
    """tenant_session is the unit-of-work handlers will use. On SQLite the
    RLS listener no-ops; this verifies the commit/rollback contract."""
    clinic_id = uuid.uuid4()
    with tenant_session(clinic_id, session_factory=session_factory) as session:
        clinics.create_clinic(
            session,
            clinic_id=clinic_id,
            name="Mehra Eye Clinic",
            whatsapp_number="+14155238886",
        )
        patients.create_patient(
            session, clinic_id=clinic_id, phone_e164="+919812345678"
        )

    with session_factory() as session:
        assert (
            patients.get_patient_by_phone(
                session, clinic_id=clinic_id, phone_e164="+919812345678"
            )
            is not None
        )

    # Exceptions roll the whole unit of work back.
    with pytest.raises(ValueError, match="boom"):
        with tenant_session(clinic_id, session_factory=session_factory) as session:
            patients.create_patient(
                session, clinic_id=clinic_id, phone_e164="+918888888888"
            )
            raise ValueError("boom")
    with session_factory() as session:
        assert (
            patients.get_patient_by_phone(
                session, clinic_id=clinic_id, phone_e164="+918888888888"
            )
            is None
        )


TEST_POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL", "")


@pytest.mark.skipif(
    not TEST_POSTGRES_URL,
    reason="RLS is Postgres-only; set TEST_POSTGRES_URL to a THROWAWAY Postgres "
    "DB (e.g. the docker-compose one) to run these.",
)
class TestPostgresRLS:
    """Proves the row-level security policies actually bite. Everything here
    queries WITHOUT clinic_id filters on purpose — only RLS separates
    tenants in these assertions."""

    @pytest.fixture()
    def pg_factory(self):
        run_migrations(TEST_POSTGRES_URL)
        engine = create_engine(TEST_POSTGRES_URL)
        yield sessionmaker(bind=engine, expire_on_commit=False)
        engine.dispose()

    def _make_clinic_with_patient(self, pg_factory, phone: str):
        clinic_id = uuid.uuid4()
        with tenant_session(clinic_id, session_factory=pg_factory) as session:
            clinics.create_clinic(
                session,
                clinic_id=clinic_id,
                name=f"Clinic {clinic_id.hex[:6]}",
                whatsapp_number=f"+1999{clinic_id.int % 10**7:07d}",
            )
            patients.create_patient(session, clinic_id=clinic_id, phone_e164=phone)
        return clinic_id

    def test_rls_isolates_tenants(self, pg_factory):
        phone = f"+9198{uuid.uuid4().int % 10**8:08d}"
        clinic_a = self._make_clinic_with_patient(pg_factory, phone)
        clinic_b = self._make_clinic_with_patient(pg_factory, phone)

        # As tenant A, an UNFILTERED select over patients sees only A's rows.
        with tenant_session(clinic_a, session_factory=pg_factory) as session:
            visible = session.execute(select(Patient)).scalars().all()
            assert visible, "tenant A should see its own patients"
            assert {p.clinic_id for p in visible} == {clinic_a}

        # As tenant A, writing a row for tenant B violates WITH CHECK.
        with pytest.raises(sa_exc.DBAPIError):
            with tenant_session(clinic_a, session_factory=pg_factory) as session:
                patients.create_patient(
                    session, clinic_id=clinic_b, phone_e164="+911234500000"
                )

    def test_no_tenant_variable_means_no_rows(self, pg_factory):
        phone = f"+9197{uuid.uuid4().int % 10**8:08d}"
        self._make_clinic_with_patient(pg_factory, phone)

        # A session that never set the tenant GUC fails CLOSED: zero rows.
        with pg_factory() as session:
            visible = session.execute(select(Patient)).scalars().all()
            assert visible == []
            consent_rows = session.execute(select(ConsentRecord)).scalars().all()
            assert consent_rows == []
            audit_rows = session.execute(select(AuditLogEntry)).scalars().all()
            assert audit_rows == []
