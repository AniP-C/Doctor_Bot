"""Session 9: the staff-dashboard endpoints. Same auth model as Session 8
(shared bearer token), FakeChannel substituted for real sends, tenant scoping
proven by a second clinic seeing nothing."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.internal_api import get_db_factory, get_messaging_channel
from app.repositories import appointments, audit, clinics, consents, patients
from app.repositories import unmatched_messages
from app.timeutil import utcnow
from tests.conftest import CLINIC_NUMBER, PATIENT_PHONE, FakeChannel

AUTH = {"Authorization": "Bearer test-token"}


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


@pytest.fixture()
def seeded(session_factory, clinic):
    """A patient with consent, an upcoming appointment, and one unmatched
    message — enough to light up every dashboard view."""
    now = utcnow()
    with session_factory() as session:
        patient = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE, name="Asha",
            source="qr", campaign="reception",
        )
        consents.record_consent(
            session, clinic_id=clinic.id, patient_id=patient.id,
            consent_type="service", channel="fake",
        )
        appointment = appointments.create_appointment(
            session, clinic_id=clinic.id, patient_id=patient.id,
            slot_start=now + timedelta(days=1),
            slot_end=now + timedelta(days=1, minutes=30),
        )
        unmatched_messages.log_unmatched(
            session, clinic_id=clinic.id, patient_id=patient.id,
            text="mera chashma kab milega", message_id="SMq",
        )
        session.commit()
    return {"patient": patient, "appointment": appointment, "clinic": clinic}


def test_all_dashboard_reads_require_token(client):
    for path in ["/internal/clinics", "/internal/overview", "/internal/patients"]:
        assert client.get(path).status_code == 401


def test_clinics_lists_the_registry(client, clinic):
    [entry] = client.get("/internal/clinics", headers=AUTH).json()
    assert entry["name"] == "Mehra Eye Clinic"
    assert entry["whatsapp_number"] == CLINIC_NUMBER


def test_overview_counts(client, seeded):
    data = client.get(
        "/internal/overview",
        params={"clinic_whatsapp_number": CLINIC_NUMBER},
        headers=AUTH,
    ).json()
    assert data["patients"] == 1
    assert data["upcoming_appointments_7d"] == 1
    assert data["unmatched_7d"] == 1
    assert data["clinic"]["timezone"] == "Asia/Kolkata"
    [today] = data["today"]
    assert today["patient"]["name"] == "Asha"


def test_patient_list_search_and_detail(client, seeded):
    rows = client.get(
        "/internal/patients",
        params={"clinic_whatsapp_number": CLINIC_NUMBER, "q": "ash"},
        headers=AUTH,
    ).json()
    assert len(rows) == 1 and rows[0]["name"] == "Asha"
    assert rows[0]["upcoming_appointment"] is not None

    assert (
        client.get(
            "/internal/patients",
            params={"clinic_whatsapp_number": CLINIC_NUMBER, "q": "zzz"},
            headers=AUTH,
        ).json()
        == []
    )

    detail = client.get(
        f"/internal/patients/{rows[0]['id']}",
        params={"clinic_whatsapp_number": CLINIC_NUMBER},
        headers=AUTH,
    ).json()
    assert detail["has_service_consent"] is True
    assert len(detail["appointments"]) == 1
    assert detail["regimens"] == []


def test_unmatched_review_queue(client, seeded):
    [row] = client.get(
        "/internal/unmatched",
        params={"clinic_whatsapp_number": CLINIC_NUMBER},
        headers=AUTH,
    ).json()
    assert row["text"] == "mera chashma kab milega"
    assert row["patient_phone"] == PATIENT_PHONE


def test_tenant_scoping_second_clinic_sees_nothing(client, session_factory, seeded):
    with session_factory() as session:
        clinics.create_clinic(
            session, name="Other Clinic", whatsapp_number="+15550000000"
        )
        session.commit()
    data = client.get(
        "/internal/overview",
        params={"clinic_whatsapp_number": "+15550000000"},
        headers=AUTH,
    ).json()
    assert data["patients"] == 0
    assert data["today"] == []


def test_staff_message_sends_and_audits(client, channel, session_factory, seeded):
    response = client.post(
        "/internal/messages",
        json={
            "clinic_whatsapp_number": CLINIC_NUMBER,
            "patient_phone": PATIENT_PHONE,
            "text": "Your report is ready — collect after 5 pm.",
        },
        headers=AUTH,
    )
    assert response.status_code == 200
    [sent] = channel.sent
    assert sent.to == PATIENT_PHONE and "report is ready" in sent.text

    with session_factory() as session:
        [event] = audit.list_events(
            session, clinic_id=seeded["clinic"].id, event_type="staff_message_sent"
        )
        # Length only — the body itself never lands in the audit log.
        assert "text" not in event.payload
        assert event.payload["length"] == len(sent.text)


def test_staff_message_blocked_without_consent(client, channel, session_factory, clinic):
    with session_factory() as session:
        patients.create_patient(
            session, clinic_id=clinic.id, phone_e164="+919000000001"
        )
        session.commit()
    response = client.post(
        "/internal/messages",
        json={
            "clinic_whatsapp_number": CLINIC_NUMBER,
            "patient_phone": "+919000000001",
            "text": "hello",
        },
        headers=AUTH,
    )
    assert response.status_code == 409
    assert channel.sent == []


def test_report_upload_sends_media(client, channel, seeded, monkeypatch, tmp_path):
    import app.internal_api as internal_api

    monkeypatch.setattr(settings, "public_base_url", "https://clinic.example")
    monkeypatch.setattr(internal_api, "MEDIA_DIR", tmp_path)

    response = client.post(
        "/internal/reports",
        data={
            "clinic_whatsapp_number": CLINIC_NUMBER,
            "patient_phone": PATIENT_PHONE,
            "caption": "",
        },
        files={"file": ("Asha blood report.pdf", b"%PDF-1.4 fake", "application/pdf")},
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    stored = response.json()["stored_name"]
    assert stored.endswith(".pdf") and "Asha" not in stored   # unguessable, no PHI
    assert (tmp_path / stored).read_bytes().startswith(b"%PDF")

    [sent] = channel.sent
    assert sent.media_urls == [f"https://clinic.example/media/{stored}"]
    assert "Mehra Eye Clinic" in sent.text                    # default caption


def test_report_upload_rejects_bad_type_and_needs_public_url(
    client, seeded, monkeypatch, tmp_path
):
    import app.internal_api as internal_api

    monkeypatch.setattr(internal_api, "MEDIA_DIR", tmp_path)
    monkeypatch.setattr(settings, "public_base_url", "https://clinic.example")
    bad = client.post(
        "/internal/reports",
        data={"clinic_whatsapp_number": CLINIC_NUMBER, "patient_phone": PATIENT_PHONE},
        files={"file": ("report.exe", b"MZ", "application/octet-stream")},
        headers=AUTH,
    )
    assert bad.status_code == 415

    monkeypatch.setattr(settings, "public_base_url", "")
    no_url = client.post(
        "/internal/reports",
        data={"clinic_whatsapp_number": CLINIC_NUMBER, "patient_phone": PATIENT_PHONE},
        files={"file": ("report.pdf", b"%PDF", "application/pdf")},
        headers=AUTH,
    )
    assert no_url.status_code == 409


def test_dashboard_page_is_served(client):
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "Staff Dashboard" in response.text
