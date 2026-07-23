"""Multi-clinic token isolation + the new staff actions: add patient, mark
visited, and the reception inbox (stored from the WhatsApp handoff)."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.conversation import InMemoryConversationStore
from app.handlers.router import handle_message
from app.internal_api import get_db_factory, get_messaging_channel
from app.repositories import appointments, clinics, patients
from app.timeutil import utcnow
from tests.conftest import CLINIC_NUMBER, PATIENT_PHONE, FakeChannel, make_inbound

ADMIN = {"Authorization": "Bearer test-token"}
OTHER_NUMBER = "+15550000000"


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


def _second_clinic(session_factory):
    with session_factory() as session:
        clinics.create_clinic(session, name="Other Clinic", whatsapp_number=OTHER_NUMBER)
        session.commit()


# --- #1 per-clinic tokens + admin ------------------------------------------


def test_clinic_token_sees_only_its_clinic(client, session_factory, clinic):
    _set_token(session_factory, CLINIC_NUMBER, "clinicA")
    _second_clinic(session_factory)
    hdr = {"Authorization": "Bearer clinicA"}

    scoped = client.get("/internal/clinics", headers=hdr).json()
    assert [c["whatsapp_number"] for c in scoped] == [CLINIC_NUMBER]

    admin = client.get("/internal/clinics", headers=ADMIN).json()
    assert len(admin) == 2


def test_clinic_token_forbidden_on_other_clinic(client, session_factory, clinic):
    _set_token(session_factory, CLINIC_NUMBER, "clinicA")
    _second_clinic(session_factory)
    hdr = {"Authorization": "Bearer clinicA"}

    assert client.get(
        "/internal/overview",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=hdr,
    ).status_code == 200
    assert client.get(
        "/internal/overview",
        params={"clinic_whatsapp_number": OTHER_NUMBER}, headers=hdr,
    ).status_code == 403


def test_bad_token_is_401_when_configured(client, clinic):
    assert client.get(
        "/internal/clinics", headers={"Authorization": "Bearer nope"}
    ).status_code == 401


# --- #2 add patient manually ------------------------------------------------


def test_add_patient_then_duplicate(client, clinic):
    r = client.post(
        "/internal/patients",
        json={"clinic_whatsapp_number": CLINIC_NUMBER, "phone_e164": "+919000000009",
              "name": "Walk In", "age": 40},
        headers=ADMIN,
    )
    assert r.status_code == 200, r.text
    assert r.json()["patient"]["name"] == "Walk In"
    assert r.json()["patient"]["age"] == 40
    assert r.json()["patient"]["source"] == "manual"

    rows = client.get(
        "/internal/patients", params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=ADMIN
    ).json()
    assert any(p["phone"] == "+919000000009" for p in rows)

    dup = client.post(
        "/internal/patients",
        json={"clinic_whatsapp_number": CLINIC_NUMBER, "phone_e164": "+919000000009"},
        headers=ADMIN,
    )
    assert dup.status_code == 409


def test_manual_patient_cannot_be_messaged_without_consent(client, channel, clinic):
    client.post(
        "/internal/patients",
        json={"clinic_whatsapp_number": CLINIC_NUMBER, "phone_e164": "+919000000010"},
        headers=ADMIN,
    )
    resp = client.post(
        "/internal/messages",
        json={"clinic_whatsapp_number": CLINIC_NUMBER,
              "patient_phone": "+919000000010", "text": "hi"},
        headers=ADMIN,
    )
    assert resp.status_code == 409
    assert channel.sent == []


# --- #5 mark visited --------------------------------------------------------


def test_mark_visited_drops_from_upcoming_keeps_patient(client, session_factory, clinic):
    now = utcnow()
    with session_factory() as session:
        patient = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE, name="Asha"
        )
        appt = appointments.create_appointment(
            session, clinic_id=clinic.id, patient_id=patient.id,
            slot_start=now + timedelta(days=1),
            slot_end=now + timedelta(days=1, minutes=30),
        )
        session.commit()
        appt_id = str(appt.id)

    params = {"clinic_whatsapp_number": CLINIC_NUMBER, "days": 14}
    assert len(client.get("/internal/appointments", params=params, headers=ADMIN).json()) == 1

    done = client.post(
        f"/internal/appointments/{appt_id}/complete",
        json={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=ADMIN,
    )
    assert done.status_code == 200, done.text
    assert done.json()["appointment"]["status"] == "completed"

    assert client.get("/internal/appointments", params=params, headers=ADMIN).json() == []
    rows = client.get(
        "/internal/patients", params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=ADMIN
    ).json()
    assert len(rows) == 1  # patient stays in the list
    assert rows[0]["visited"] is True  # promoted by the visit


def test_patients_view_filter_promotion_flow(client, session_factory, clinic):
    """A WhatsApp-only booker is NOT in the Patients view until marked
    visited; reception-added patients are in it from the start."""
    now = utcnow()
    with session_factory() as session:
        booker = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE, name="Booker"
        )
        appt = appointments.create_appointment(
            session, clinic_id=clinic.id, patient_id=booker.id,
            slot_start=now + timedelta(days=1),
            slot_end=now + timedelta(days=1, minutes=30),
        )
        patients.create_patient(
            session, clinic_id=clinic.id, phone_e164="+919000000042",
            name="Walk In", source="manual",
        )
        session.commit()
        appt_id = str(appt.id)

    def names(view):
        rows = client.get(
            "/internal/patients",
            params={"clinic_whatsapp_number": CLINIC_NUMBER, "view": view},
            headers=ADMIN,
        ).json()
        return sorted(r["name"] for r in rows)

    assert names("patients") == ["Walk In"]           # booker hidden until visited
    assert names("all") == ["Booker", "Walk In"]      # toggle shows everyone

    client.post(
        f"/internal/appointments/{appt_id}/complete",
        json={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=ADMIN,
    )
    assert names("patients") == ["Booker", "Walk In"]  # visit promoted them


# --- #4 reception inbox -----------------------------------------------------


def test_reception_message_stored_and_resolvable(client, session_factory, clinic, channel):
    store = InMemoryConversationStore()
    handle_message(channel, make_inbound("Hi"), session_factory=session_factory, store=store)
    handle_message(channel, make_inbound("6"), session_factory=session_factory, store=store)
    handle_message(
        channel, make_inbound("Please ask the doctor to call me", message_id="SMr"),
        session_factory=session_factory, store=store,
    )

    rows = client.get(
        "/internal/reception", params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=ADMIN
    ).json()
    assert len(rows) == 1
    assert rows[0]["text"] == "Please ask the doctor to call me"
    assert rows[0]["patient_phone"] == PATIENT_PHONE

    resolved = client.post(
        f"/internal/reception/{rows[0]['id']}/resolve",
        json={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=ADMIN,
    )
    assert resolved.status_code == 200
    assert client.get(
        "/internal/reception", params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=ADMIN
    ).json() == []
