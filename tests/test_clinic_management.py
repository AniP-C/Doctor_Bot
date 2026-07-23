"""Admin clinic management: add/remove clinics with auto-generated tokens.

'Remove' is a soft delete (is_active=False): the webhook stops answering that
clinic's number and the reminder engine skips it, but no data is touched and
it's reversible. Only the admin token may manage clinics — a clinic-scoped
token must never create/remove/rotate (even for itself).
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.conversation import InMemoryConversationStore
from app.handlers.router import handle_message
from app.internal_api import get_db_factory, get_messaging_channel
from app.repositories import clinics, reminders as reminders_repo
from app.scheduling.engine import send_due_reminders
from app.timeutil import utcnow
from tests.conftest import CLINIC_NUMBER, PATIENT_PHONE, FakeChannel, make_inbound

ADMIN = {"Authorization": "Bearer test-token"}
NEW_CLINIC_NUMBER = "+15559990000"


@pytest.fixture()
def channel():
    return FakeChannel()


@pytest.fixture()
def client(session_factory, channel, monkeypatch):
    from app.main import app

    monkeypatch.setattr(settings, "internal_api_token", "test-token")
    app.dependency_overrides[get_db_factory] = lambda: session_factory
    app.dependency_overrides[get_messaging_channel] = lambda: channel
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _set_token(session_factory, whatsapp_number, token):
    with session_factory() as session:
        c = clinics.get_clinic_by_whatsapp_number(session, whatsapp_number)
        clinics.set_dashboard_token(session, c, token)
        session.commit()


# --- whoami -----------------------------------------------------------------


def test_whoami_reports_admin_and_clinic_roles(client, session_factory, clinic):
    assert client.get("/internal/whoami", headers=ADMIN).json() == {
        "role": "admin", "clinic_id": None,
    }
    _set_token(session_factory, CLINIC_NUMBER, "clinicA")
    who = client.get("/internal/whoami", headers={"Authorization": "Bearer clinicA"}).json()
    assert who["role"] == "clinic"
    assert who["clinic_id"] == str(clinic.id)


# --- create clinic (auto token) ---------------------------------------------


def test_admin_creates_clinic_with_auto_token(client):
    r = client.post(
        "/internal/clinics",
        json={"name": "New Clinic", "whatsapp_number": NEW_CLINIC_NUMBER},
        headers=ADMIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["clinic"]["name"] == "New Clinic"
    assert body["clinic"]["is_active"] is True
    assert body["clinic"]["has_token"] is True
    assert len(body["dashboard_token"]) > 20

    # The auto-generated token actually works for that clinic, scoped to it.
    hdr = {"Authorization": "Bearer " + body["dashboard_token"]}
    who = client.get("/internal/whoami", headers=hdr).json()
    assert who["role"] == "clinic" and who["clinic_id"] == body["clinic"]["id"]


def test_duplicate_whatsapp_number_rejected(client, clinic):
    r = client.post(
        "/internal/clinics",
        json={"name": "Dup", "whatsapp_number": CLINIC_NUMBER},
        headers=ADMIN,
    )
    assert r.status_code == 409


def test_clinic_token_cannot_create_clinics(client, session_factory, clinic):
    _set_token(session_factory, CLINIC_NUMBER, "clinicA")
    r = client.post(
        "/internal/clinics",
        json={"name": "Sneaky", "whatsapp_number": NEW_CLINIC_NUMBER},
        headers={"Authorization": "Bearer clinicA"},
    )
    assert r.status_code == 403


# --- deactivate / reactivate (remove / restore) -----------------------------


def test_deactivate_stops_webhook_and_reminders_but_keeps_data(
    client, session_factory, clinic, channel
):
    store = InMemoryConversationStore()
    # Sanity: the clinic answers before removal.
    handle_message(channel, make_inbound("Hi"), session_factory=session_factory, store=store)
    assert len(channel.sent) == 1

    r = client.post(
        f"/internal/clinics/{clinic.id}/deactivate", json={}, headers=ADMIN
    )
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is False

    # Inbound messages to the now-removed clinic are dropped, not answered —
    # identical to an unregistered number.
    channel.sent.clear()
    handle_message(
        channel, make_inbound("hello again"), session_factory=session_factory, store=store
    )
    assert channel.sent == []

    # But the patient/appointment/audit history is untouched: the admin API
    # can still resolve the clinic by number to inspect it.
    detail = client.get(
        "/internal/overview", params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=ADMIN
    )
    assert detail.status_code == 200
    assert detail.json()["patients"] == 1  # the patient created above still exists


def test_reactivate_restores_webhook_answering(client, session_factory, clinic, channel):
    store = InMemoryConversationStore()
    client.post(f"/internal/clinics/{clinic.id}/deactivate", json={}, headers=ADMIN)
    client.post(f"/internal/clinics/{clinic.id}/reactivate", json={}, headers=ADMIN)

    handle_message(channel, make_inbound("Hi"), session_factory=session_factory, store=store)
    assert len(channel.sent) == 1


def test_deactivated_clinic_excluded_from_reminder_engine(session_factory, clinic):
    with session_factory() as session:
        from app.repositories import patients, consents, regimens
        from zoneinfo import ZoneInfo
        from datetime import datetime

        patient = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE, name="Asha"
        )
        consents.record_consent(
            session, clinic_id=clinic.id, patient_id=patient.id,
            consent_type="service", channel="fake",
        )
        due = utcnow() - timedelta(minutes=1)
        local = due.astimezone(ZoneInfo(clinic.timezone))
        reminders_repo.schedule_reminder(
            session, clinic_id=clinic.id, patient_id=patient.id, kind="medicine",
            payload={"text": "Medicine reminder", "regimen_id": str(patient.id)},
            send_at=due,
        )
        # Re-fetch within THIS session before mutating — `clinic` is a
        # detached instance from the fixture's own (closed) session, so
        # setting is_active on it directly would never get tracked/flushed.
        same_session_clinic = clinics.get_clinic(session, clinic.id)
        clinics.deactivate_clinic(session, same_session_clinic)
        session.commit()

    channel = FakeChannel()
    sent = send_due_reminders(session_factory=session_factory, channel=channel)
    assert sent == 0  # the deactivated clinic's due reminder is skipped entirely
    assert channel.sent == []


def test_clinic_token_cannot_deactivate_or_reactivate(client, session_factory, clinic):
    _set_token(session_factory, CLINIC_NUMBER, "clinicA")
    hdr = {"Authorization": "Bearer clinicA"}
    assert client.post(
        f"/internal/clinics/{clinic.id}/deactivate", json={}, headers=hdr
    ).status_code == 403
    assert client.post(
        f"/internal/clinics/{clinic.id}/reactivate", json={}, headers=hdr
    ).status_code == 403


# --- token rotation ----------------------------------------------------------


def test_rotate_token_invalidates_old_and_issues_new(client, session_factory, clinic):
    _set_token(session_factory, CLINIC_NUMBER, "old-token")
    old_hdr = {"Authorization": "Bearer old-token"}
    assert client.get("/internal/whoami", headers=old_hdr).status_code == 200

    r = client.post(f"/internal/clinics/{clinic.id}/rotate-token", json={}, headers=ADMIN)
    assert r.status_code == 200, r.text
    new_token = r.json()["dashboard_token"]
    assert new_token != "old-token"

    assert client.get("/internal/whoami", headers=old_hdr).status_code == 401
    new_hdr = {"Authorization": "Bearer " + new_token}
    assert client.get("/internal/whoami", headers=new_hdr).status_code == 200


def test_clinic_token_cannot_rotate_its_own_token(client, session_factory, clinic):
    _set_token(session_factory, CLINIC_NUMBER, "clinicA")
    r = client.post(
        f"/internal/clinics/{clinic.id}/rotate-token", json={},
        headers={"Authorization": "Bearer clinicA"},
    )
    assert r.status_code == 403


# --- listing reflects status -------------------------------------------------


def test_admin_clinic_list_shows_status_and_token_flag(client, clinic):
    rows = client.get("/internal/clinics", headers=ADMIN).json()
    [row] = rows
    assert row["is_active"] is True
    assert row["has_token"] is False  # no token set on the base fixture clinic

    client.post(f"/internal/clinics/{clinic.id}/deactivate", json={}, headers=ADMIN)
    rows = client.get("/internal/clinics", headers=ADMIN).json()
    assert rows[0]["is_active"] is False
