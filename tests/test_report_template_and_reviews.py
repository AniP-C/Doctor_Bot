"""Report delivery via WhatsApp template (24h-window-closed pass) + the
two-step Google Review flow."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.conversation import InMemoryConversationStore
from app.handlers.router import handle_message
from app.internal_api import get_db_factory, get_messaging_channel
from app.repositories import (
    appointments,
    clinic_profiles,
    consents,
    patients,
    pending_reports,
    reception,
    review_requests,
)
from app.scheduling import reviews as reviews_flow
from app.scheduling.engine import send_due_reminders
from app.timeutil import utcnow
from tests.conftest import CLINIC_NUMBER, PATIENT_PHONE, FakeChannel, make_inbound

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
    """Consented but never messaged — reply window closed by default, the
    common case these flows exist for."""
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


def _open_window(session_factory, clinic, patient):
    with session_factory() as session:
        patients.touch_last_inbound(
            session, patients.get_patient(session, clinic_id=clinic.id, patient_id=patient.id),
            when=utcnow(),
        )
        session.commit()


# --- report delivery via template -------------------------------------------


def test_report_sends_template_when_window_closed(client, channel, session_factory, clinic, patient):
    response = client.post(
        "/internal/reports",
        data={"clinic_whatsapp_number": CLINIC_NUMBER, "patient_phone": PATIENT_PHONE},
        files={"file": ("report.pdf", b"%PDF-1.4 fake", "application/pdf")},
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    assert response.json()["via_template"] is True

    [sent] = channel.sent
    assert sent.template_name == settings.report_template_name
    assert sent.template_language == settings.report_template_language

    with session_factory() as session:
        pending = pending_reports.latest_pending_for_patient(
            session, clinic_id=clinic.id, patient_id=patient.id
        )
        assert pending is not None
        assert pending.stored_filename is not None


def test_report_uses_direct_send_when_window_open(client, channel, session_factory, clinic, patient):
    _open_window(session_factory, clinic, patient)
    response = client.post(
        "/internal/reports",
        data={"clinic_whatsapp_number": CLINIC_NUMBER, "patient_phone": PATIENT_PHONE},
        headers=AUTH,
    )
    assert response.status_code == 200, response.text
    assert response.json()["via_template"] is False
    [sent] = channel.sent
    assert sent.template_name is None


def test_report_button_tap_delivers_pending_file(
    session_factory, clinic, patient, monkeypatch
):
    monkeypatch.setattr(settings, "public_base_url", "https://example.ngrok-free.app")
    with session_factory() as session:
        pending_reports.create(
            session, clinic_id=clinic.id, patient_id=patient.id,
            stored_filename="abc123.pdf",
        )
        session.commit()

    channel = FakeChannel()
    handle_message(
        channel,
        make_inbound("Send Report Here", interactive_id="SEND_REPORT_HERE"),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    [sent] = channel.sent
    assert sent.media_urls == ["https://example.ngrok-free.app/media/abc123.pdf"]

    with session_factory() as session:
        pending = pending_reports.latest_pending_for_patient(
            session, clinic_id=clinic.id, patient_id=patient.id
        )
        assert pending is None  # no longer pending — it was delivered


def test_report_button_tap_no_file_sends_text_notice(session_factory, clinic, patient):
    with session_factory() as session:
        pending_reports.create(
            session, clinic_id=clinic.id, patient_id=patient.id, stored_filename=None,
        )
        session.commit()

    channel = FakeChannel()
    handle_message(
        channel,
        make_inbound("x", interactive_id="SEND_REPORT_HERE"),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    [sent] = channel.sent
    assert sent.media_urls == []
    assert "ready" in sent.text.lower()


def test_report_button_tap_with_no_pending_report_falls_back(session_factory, clinic, patient):
    channel = FakeChannel()
    handle_message(
        channel,
        make_inbound("x", interactive_id="SEND_REPORT_HERE"),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    [sent] = channel.sent
    assert "no report" in sent.text.lower()


# --- two-step Google Review flow ---------------------------------------------


@pytest.fixture()
def appointment(session_factory, clinic, patient):
    now = utcnow()
    with session_factory() as session:
        appt = appointments.create_appointment(
            session, clinic_id=clinic.id, patient_id=patient.id,
            slot_start=now - timedelta(hours=1), slot_end=now - timedelta(minutes=30),
        )
        session.commit()
    return appt


def test_mark_visited_schedules_review_request(client, session_factory, clinic, appointment):
    r = client.post(
        f"/internal/appointments/{appointment.id}/complete",
        json={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    )
    assert r.status_code == 200, r.text
    with session_factory() as session:
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        assert review is not None and review.status == "scheduled"


def test_review_request_sends_step1_when_window_open(
    session_factory, clinic, patient, appointment
):
    _open_window(session_factory, clinic, patient)
    with session_factory() as session:
        review_requests.create(
            session, clinic_id=clinic.id, patient_id=patient.id,
            appointment_id=appointment.id,
        )
        from app.repositories import reminders
        reminders.schedule_reminder(
            session, clinic_id=clinic.id, patient_id=patient.id, kind="review_request",
            payload={}, send_at=utcnow() - timedelta(minutes=1), ref_id=appointment.id,
        )
        session.commit()

    channel = FakeChannel()
    sent = send_due_reminders(session_factory=session_factory, channel=channel)
    assert sent == 1
    [msg] = channel.sent
    assert msg.text == reviews_flow.STEP1_TEXT
    # 5-star scale, best first (renders as a WhatsApp list — 5 > 3-button cap).
    assert [o.id for o in msg.options] == [
        "review:5", "review:4", "review:3", "review:2", "review:1",
    ]

    with session_factory() as session:
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        assert review.status == "step1_sent"


def test_review_request_awaiting_staff_when_window_closed(
    session_factory, clinic, patient, appointment
):
    with session_factory() as session:
        review_requests.create(
            session, clinic_id=clinic.id, patient_id=patient.id,
            appointment_id=appointment.id,
        )
        from app.repositories import reminders
        reminders.schedule_reminder(
            session, clinic_id=clinic.id, patient_id=patient.id, kind="review_request",
            payload={}, send_at=utcnow() - timedelta(minutes=1), ref_id=appointment.id,
        )
        session.commit()

    channel = FakeChannel()
    sent = send_due_reminders(session_factory=session_factory, channel=channel)
    assert sent == 0
    assert channel.sent == []  # never attempted — no wasted/failed send

    with session_factory() as session:
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        assert review.status == "awaiting_staff"


def test_review_5_star_tap_sends_configured_link(session_factory, clinic, patient, appointment):
    with session_factory() as session:
        clinic_profiles.upsert_profile(
            session, clinic_id=clinic.id, google_review_url="https://g.page/r/xyz/review"
        )
        review_requests.create(
            session, clinic_id=clinic.id, patient_id=patient.id, appointment_id=appointment.id,
        )
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        review_requests.mark_step1_sent(session, review, when=utcnow())
        session.commit()

    channel = FakeChannel()
    handle_message(
        channel, make_inbound("⭐⭐⭐⭐⭐ Excellent", interactive_id="review:5"),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    [sent] = channel.sent
    assert "https://g.page/r/xyz/review" in sent.text

    with session_factory() as session:
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        assert review.status == "positive"


def test_review_4_star_tap_thanks_without_link_or_escalation(
    session_factory, clinic, patient, appointment
):
    """4 stars is good — but only 5 earns the public review link, and it's
    not a complaint either, so no reception follow-up."""
    with session_factory() as session:
        clinic_profiles.upsert_profile(
            session, clinic_id=clinic.id, google_review_url="https://g.page/r/xyz/review"
        )
        review_requests.create(
            session, clinic_id=clinic.id, patient_id=patient.id, appointment_id=appointment.id,
        )
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        review_requests.mark_step1_sent(session, review, when=utcnow())
        session.commit()

    channel = FakeChannel()
    handle_message(
        channel, make_inbound("⭐⭐⭐⭐ Good", interactive_id="review:4"),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    [sent] = channel.sent
    assert "http" not in sent.text                      # no link below 5 stars
    with session_factory() as session:
        assert reception.list_open(session, clinic_id=clinic.id) == []  # no escalation


def test_review_good_tap_without_url_configured_degrades_gracefully(
    session_factory, clinic, patient, appointment
):
    with session_factory() as session:
        review_requests.create(
            session, clinic_id=clinic.id, patient_id=patient.id, appointment_id=appointment.id,
        )
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        review_requests.mark_step1_sent(session, review, when=utcnow())
        session.commit()

    channel = FakeChannel()
    handle_message(
        channel, make_inbound("x", interactive_id="review:5"),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    [sent] = channel.sent
    assert "http" not in sent.text  # no broken/missing link shown to the patient


@pytest.mark.parametrize("star_id", ["review:1", "review:2", "review:3"])
def test_review_low_star_tap_routes_to_reception(
    session_factory, clinic, patient, appointment, star_id
):
    with session_factory() as session:
        clinic_profiles.upsert_profile(
            session, clinic_id=clinic.id, google_review_url="https://g.page/r/xyz/review"
        )
        review_requests.create(
            session, clinic_id=clinic.id, patient_id=patient.id, appointment_id=appointment.id,
        )
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        review_requests.mark_step1_sent(session, review, when=utcnow())
        session.commit()

    channel = FakeChannel()
    handle_message(
        channel, make_inbound("x", interactive_id=star_id),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    [sent] = channel.sent
    assert "http" not in sent.text  # never a public review link below 5 stars

    with session_factory() as session:
        [entry] = reception.list_open(session, clinic_id=clinic.id)
        assert entry.patient_id == patient.id
        assert star_id[-1] in entry.text  # the star count is recorded for staff
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        assert review.status == "negative"


# --- dashboard manual trigger endpoints --------------------------------------


def test_review_requests_dashboard_list_send_skip(
    client, channel, session_factory, clinic, patient, appointment
):
    with session_factory() as session:
        review_requests.create(
            session, clinic_id=clinic.id, patient_id=patient.id, appointment_id=appointment.id,
        )
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        review_requests.mark_awaiting_staff(session, review)
        session.commit()
        review_id = str(review.id)

    rows = client.get(
        "/internal/review-requests", params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH
    ).json()
    assert len(rows) == 1 and rows[0]["id"] == review_id

    # Staff manually trigger it (e.g. the patient just messaged again) — the
    # endpoint sends step 1 exactly like the auto-send path would have.
    sent_resp = client.post(
        f"/internal/review-requests/{review_id}/send",
        json={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    )
    assert sent_resp.status_code == 200, sent_resp.text
    assert sent_resp.json()["status"] == "step1_sent"
    [sent] = channel.sent
    assert sent.text == reviews_flow.STEP1_TEXT

    # It's no longer awaiting staff — the list is empty now.
    assert client.get(
        "/internal/review-requests", params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH
    ).json() == []


def test_review_requests_dashboard_skip(client, session_factory, clinic, patient, appointment):
    with session_factory() as session:
        review_requests.create(
            session, clinic_id=clinic.id, patient_id=patient.id, appointment_id=appointment.id,
        )
        review = review_requests.get_by_appointment(
            session, clinic_id=clinic.id, appointment_id=appointment.id
        )
        review_requests.mark_awaiting_staff(session, review)
        session.commit()
        review_id = str(review.id)

    skipped = client.post(
        f"/internal/review-requests/{review_id}/skip",
        json={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    )
    assert skipped.status_code == 200
    assert skipped.json()["status"] == "skipped"

    assert client.get(
        "/internal/review-requests", params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH
    ).json() == []
