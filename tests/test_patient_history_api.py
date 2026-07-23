"""Session 9: patient-history dashboard endpoints — instruction chips, basic-
info edit, prescriptions (optional attachment), follow-ups, dose-optional
regimen."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.internal_api import get_db_factory, get_messaging_channel
from app.repositories import consents, patients, regimens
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
def patient(session_factory, clinic):
    with session_factory() as session:
        p = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE, name="Asha"
        )
        consents.record_consent(
            session, clinic_id=clinic.id, patient_id=p.id,
            consent_type="service", channel="fake",
        )
        session.commit()
    return p


def test_regimen_without_dose(client, patient, session_factory, clinic):
    """Dose is optional now — a regimen with instructions but no mg saves and
    schedules, and the reminder text omits the dose cleanly."""
    body = {
        "clinic_whatsapp_number": CLINIC_NUMBER,
        "patient_phone": PATIENT_PHONE,
        "medicine_name": "Metformin",
        "times": ["09:00", "21:00"],
        "start_date": str(date.today() + timedelta(days=1)),
        "end_date": str(date.today() + timedelta(days=3)),
        "note": "Khane ke baad",
        "entered_by": "dr",
    }
    r = client.post("/internal/regimens", json=body, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["reminders_scheduled"] == 6           # 2/day × 3 days

    with session_factory() as session:
        [regimen] = regimens.list_for_patient(
            session, clinic_id=clinic.id, patient_id=patient.id
        )
        assert regimen.dose is None
        from app.scheduling.medicine import reminder_text
        text = reminder_text(clinic.name, regimen)
        assert "Metformin" in text and "—" not in text     # no dangling dose dash
        assert "Khane ke baad" in text                      # note carried verbatim


def test_instruction_hints_roundtrip(client, clinic):
    assert client.get(
        "/internal/instruction-hints",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json() == []

    client.post("/internal/instruction-hints",
                json={"clinic_whatsapp_number": CLINIC_NUMBER, "text": "Doodh ke saath"},
                headers=AUTH)
    # idempotent re-add
    client.post("/internal/instruction-hints",
                json={"clinic_whatsapp_number": CLINIC_NUMBER, "text": "Doodh ke saath"},
                headers=AUTH)
    hints = client.get(
        "/internal/instruction-hints",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert hints == ["Doodh ke saath"]


def test_patient_edit_name_age_phone(client, patient):
    r = client.patch(
        f"/internal/patients/{patient.id}",
        json={"clinic_whatsapp_number": CLINIC_NUMBER, "name": "Asha Devi",
              "age": 54, "phone_e164": "+919800000000"},
        headers=AUTH,
    )
    assert r.status_code == 200, r.text
    p = r.json()["patient"]
    assert p["name"] == "Asha Devi" and p["age"] == 54 and p["phone"] == "+919800000000"


def test_patient_edit_phone_clash_409(client, patient, session_factory, clinic):
    with session_factory() as session:
        patients.create_patient(
            session, clinic_id=clinic.id, phone_e164="+919811111111", name="Other"
        )
        session.commit()
    r = client.patch(
        f"/internal/patients/{patient.id}",
        json={"clinic_whatsapp_number": CLINIC_NUMBER, "phone_e164": "+919811111111"},
        headers=AUTH,
    )
    assert r.status_code == 409


def test_add_prescription_with_and_without_attachment(
    client, patient, monkeypatch, tmp_path
):
    import app.internal_api as internal_api
    media_dir = tmp_path / "media"          # dedicated dir (tmp_path also holds the test DB)
    monkeypatch.setattr(internal_api, "MEDIA_DIR", media_dir)

    no_file = client.post(
        f"/internal/patients/{patient.id}/prescriptions",
        data={"clinic_whatsapp_number": CLINIC_NUMBER,
              "text": "Metformin 500mg 1-0-1, 10 days", "entered_by": "dr"},
        headers=AUTH,
    )
    assert no_file.status_code == 200, no_file.text

    with_file = client.post(
        f"/internal/patients/{patient.id}/prescriptions",
        data={"clinic_whatsapp_number": CLINIC_NUMBER,
              "text": "Amoxicillin 250mg", "entered_by": "dr"},
        files={"file": ("rx.pdf", b"%PDF-1.4", "application/pdf")},
        headers=AUTH,
    )
    assert with_file.status_code == 200, with_file.text

    detail = client.get(
        f"/internal/patients/{patient.id}",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert len(detail["prescriptions"]) == 2
    attached = [p for p in detail["prescriptions"] if p["has_attachment"]]
    assert len(attached) == 1
    assert len(list(media_dir.iterdir())) == 1            # only one file stored


def test_add_follow_up_optional_fields(client, patient):
    r = client.post(
        f"/internal/patients/{patient.id}/follow-ups",
        json={"clinic_whatsapp_number": CLINIC_NUMBER, "entered_by": "dr",
              "due_date": str(date.today() + timedelta(days=14)),
              "note": "Review sugar levels"},
        headers=AUTH,
    )
    assert r.status_code == 200, r.text

    detail = client.get(
        f"/internal/patients/{patient.id}",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert len(detail["follow_ups"]) == 1
    assert detail["follow_ups"][0]["note"] == "Review sugar levels"
    assert detail["adherence"] == {"confirmed": 0, "awaiting": 0,
                                    "no_response": 0, "skipped": 0}


def test_follow_up_mark_done(client, patient):
    created = client.post(
        f"/internal/patients/{patient.id}/follow-ups",
        json={"clinic_whatsapp_number": CLINIC_NUMBER, "entered_by": "dr",
              "note": "Review sugar levels"},
        headers=AUTH,
    ).json()
    follow_up_id = created["follow_up_id"]

    detail = client.get(
        f"/internal/patients/{patient.id}",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert detail["follow_ups"][0]["status"] == "open"

    done = client.post(
        f"/internal/patients/{patient.id}/follow-ups/{follow_up_id}/done",
        json={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "done"

    detail = client.get(
        f"/internal/patients/{patient.id}",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert detail["follow_ups"][0]["status"] == "done"
