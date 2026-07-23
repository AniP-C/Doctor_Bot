"""WhatsApp 24h reply-window visibility + the review-queue (unmatched
messages) open/handled lifecycle that mirrors reception's, plus the sidebar
inbox-counts badge endpoint."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.internal_api import get_db_factory, get_messaging_channel
from app.repositories import patients, reception, unmatched_messages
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
def patient(session_factory, clinic):
    with session_factory() as session:
        p = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE, name="Asha"
        )
        session.commit()
    return p


# --- reply window -----------------------------------------------------------


def test_reply_window_open_just_after_message(client, session_factory, clinic, patient):
    with session_factory() as session:
        patients.touch_last_inbound(
            session, patients.get_patient(session, clinic_id=clinic.id, patient_id=patient.id),
            when=utcnow(),
        )
        session.commit()
    detail = client.get(
        f"/internal/patients/{patient.id}",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert detail["patient"]["reply_window_open"] is True
    assert detail["patient"]["reply_window_closes_at"] is not None


def test_reply_window_closed_after_25_hours(client, session_factory, clinic, patient):
    with session_factory() as session:
        patients.touch_last_inbound(
            session, patients.get_patient(session, clinic_id=clinic.id, patient_id=patient.id),
            when=utcnow() - timedelta(hours=25),
        )
        session.commit()
    detail = client.get(
        f"/internal/patients/{patient.id}",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert detail["patient"]["reply_window_open"] is False


def test_reply_window_closed_when_never_messaged(client, patient):
    """A manually-added patient with no inbound message ever has no window."""
    detail = client.get(
        f"/internal/patients/{patient.id}",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert detail["patient"]["reply_window_open"] is False
    assert detail["patient"]["reply_window_closes_at"] is None


# --- review queue ("Unanswered questions") open/handled lifecycle -----------


def test_unmatched_defaults_to_open_only_and_resolve_removes_it(
    client, session_factory, clinic, patient
):
    with session_factory() as session:
        unmatched_messages.log_unmatched(
            session, clinic_id=clinic.id, patient_id=patient.id,
            text="mera chashma kab milega", message_id="SMq",
        )
        session.commit()

    rows = client.get(
        "/internal/unmatched",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert len(rows) == 1
    assert "reply_window_open" in rows[0]        # window info attached per row
    entry_id = rows[0]["id"]

    resolved = client.post(
        f"/internal/unmatched/{entry_id}/resolve",
        json={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "handled"

    # Handled entries drop out of the default (open-only) list — this is the
    # fix for "replying leaves the queue looking untouched".
    rows_after = client.get(
        "/internal/unmatched",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert rows_after == []


# --- sidebar inbox-counts badge ----------------------------------------------


def test_inbox_counts(client, session_factory, clinic, patient):
    assert client.get(
        "/internal/inbox-counts",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json() == {"reception_open": 0, "unmatched_open": 0}

    with session_factory() as session:
        unmatched_messages.log_unmatched(
            session, clinic_id=clinic.id, patient_id=patient.id, text="q1",
        )
        reception.create(
            session, clinic_id=clinic.id, patient_id=patient.id, text="call me back",
        )
        session.commit()

    counts = client.get(
        "/internal/inbox-counts",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()
    assert counts == {"reception_open": 1, "unmatched_open": 1}
