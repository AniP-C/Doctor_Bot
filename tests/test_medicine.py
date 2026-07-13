"""Session 8 acceptance tests: creating a regimen via the internal endpoint
produces the right future reminders at the right (clinic-local) times; the
engine delivers them; ending early stops future sends; auth is enforced.
"""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.internal_api import get_db_factory
from app.models import ScheduledReminder
from app.repositories import audit, consents, patients, reminders
from app.scheduling.engine import send_due_reminders
from app.timeutil import ensure_utc, utcnow
from tests.conftest import CLINIC_NUMBER, FakeChannel

AUTH = {"Authorization": "Bearer test-token"}
IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture()
def client(session_factory, monkeypatch):
    from app.main import app

    monkeypatch.setattr(settings, "internal_api_token", "test-token")
    app.dependency_overrides[get_db_factory] = lambda: session_factory
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture()
def consented_patient(session_factory, clinic):
    with session_factory() as session:
        patient = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164="+919812345678"
        )
        consents.record_consent(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            consent_type="service",
            channel="fake",
        )
        session.commit()
    return patient


def _regimen_body(**overrides) -> dict:
    tomorrow = (datetime.now(IST) + timedelta(days=1)).date()
    body = {
        "clinic_whatsapp_number": CLINIC_NUMBER,
        "patient_phone": "+919812345678",
        "medicine_name": "Metformin",
        "dose": "500 mg",
        "times": ["09:00", "21:00"],
        "start_date": str(tomorrow),
        "end_date": str(tomorrow + timedelta(days=1)),
        "note": "Take with food",
        "entered_by": "reception-1",
    }
    body.update(overrides)
    return body


def test_auth_required(client, consented_patient, monkeypatch):
    assert client.post("/internal/regimens", json=_regimen_body()).status_code == 401
    assert (
        client.post(
            "/internal/regimens",
            json=_regimen_body(),
            headers={"Authorization": "Bearer wrong"},
        ).status_code
        == 401
    )
    monkeypatch.setattr(settings, "internal_api_token", "")
    assert (
        client.post("/internal/regimens", json=_regimen_body(), headers=AUTH).status_code
        == 503
    )


def test_create_regimen_schedules_correct_reminders(
    client, session_factory, clinic, consented_patient
):
    response = client.post("/internal/regimens", json=_regimen_body(), headers=AUTH)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["reminders_scheduled"] == 4          # 2 days × 2 times
    assert data["horizon_capped"] is False

    tomorrow = (datetime.now(IST) + timedelta(days=1)).date()
    expected_first = datetime.combine(tomorrow, time(9, 0), tzinfo=IST).astimezone(
        timezone.utc
    )
    with session_factory() as session:
        rows = session.execute(select(ScheduledReminder)).scalars().all()
        assert len(rows) == 4
        assert all(r.kind == "medicine" and r.status == "pending" for r in rows)
        first = min(rows, key=lambda r: ensure_utc(r.send_at))
        assert ensure_utc(first.send_at) == expected_first   # IST → UTC conversion
        # Name + dose + the receptionist's note VERBATIM.
        assert first.payload["text"] == (
            "Medicine reminder from Mehra Eye Clinic: Metformin — 500 mg. Take with food"
        )
        [event] = audit.list_events(session, clinic_id=clinic.id, event_type="regimen_created")
        assert event.payload["reminders_scheduled"] == 4
        assert "Metformin" not in str(event.payload)  # no clinical content in audit


def test_note_omitted_when_not_provided(client, session_factory, consented_patient):
    body = _regimen_body(note=None, times=["09:00"])
    client.post("/internal/regimens", json=body, headers=AUTH)
    with session_factory() as session:
        row = session.execute(select(ScheduledReminder)).scalars().first()
        assert row.payload["text"].endswith("Metformin — 500 mg.")


def test_engine_delivers_due_medicine_reminder(session_factory, clinic, consented_patient):
    with session_factory() as session:
        reminders.schedule_reminder(
            session,
            clinic_id=clinic.id,
            patient_id=consented_patient.id,
            kind="medicine",
            payload={"text": "Medicine reminder from Mehra Eye Clinic: X — 1 tab."},
            send_at=utcnow() - timedelta(minutes=1),
        )
        session.commit()
    channel = FakeChannel()
    assert send_due_reminders(session_factory=session_factory, channel=channel) == 1
    assert channel.sent[0].text.startswith("Medicine reminder")


def test_end_regimen_cancels_future_sends(client, session_factory, clinic, consented_patient):
    tomorrow = (datetime.now(IST) + timedelta(days=1)).date()
    body = _regimen_body(
        times=["09:00"],
        end_date=str(tomorrow + timedelta(days=40)),  # past the 30-day horizon
    )
    created = client.post("/internal/regimens", json=body, headers=AUTH).json()
    assert created["horizon_capped"] is True
    assert created["reminders_scheduled"] > 20

    ended = client.post(
        f"/internal/regimens/{created['regimen_id']}/end",
        json={"clinic_whatsapp_number": CLINIC_NUMBER},
        headers=AUTH,
    )
    assert ended.status_code == 200
    assert ended.json()["reminders_cancelled"] == created["reminders_scheduled"]

    with session_factory() as session:
        rows = session.execute(select(ScheduledReminder)).scalars().all()
        assert all(r.status == "cancelled" for r in rows)
        assert audit.list_events(session, clinic_id=clinic.id, event_type="regimen_ended")


def test_no_consent_is_rejected(client, session_factory, clinic):
    with session_factory() as session:
        patients.create_patient(session, clinic_id=clinic.id, phone_e164="+919899999999")
        session.commit()
    body = _regimen_body(patient_phone="+919899999999")
    assert client.post("/internal/regimens", json=body, headers=AUTH).status_code == 409


def test_unknown_patient_and_bad_times(client, consented_patient):
    assert (
        client.post(
            "/internal/regimens",
            json=_regimen_body(patient_phone="+910000000000"),
            headers=AUTH,
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/internal/regimens", json=_regimen_body(times=["25:00"]), headers=AUTH
        ).status_code
        == 422
    )
