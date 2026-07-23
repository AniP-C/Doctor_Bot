"""Session 7 acceptance tests: booking creates a ScheduledReminder; the
worker sends past-due reminders and flips status; re-running never
double-sends; consent is re-checked at send time.
"""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.conversation import InMemoryConversationStore
from app.handlers.router import handle_message
from app.repositories import audit, clinic_profiles, consents, patients, reminders
from app.scheduling.engine import send_due_reminders
from app.timeutil import ensure_utc, utcnow
from tests.conftest import FakeChannel, make_inbound

_DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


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


def _schedule(session_factory, clinic, patient, *, minutes_from_now, text="Take care!"):
    with session_factory() as session:
        reminder = reminders.schedule_reminder(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            kind="follow_up",
            payload={"text": text},
            send_at=utcnow() + timedelta(minutes=minutes_from_now),
        )
        session.commit()
    return reminder


def test_due_reminder_sent_once(session_factory, clinic, consented_patient):
    _schedule(session_factory, clinic, consented_patient, minutes_from_now=-5)
    channel = FakeChannel()

    assert send_due_reminders(session_factory=session_factory, channel=channel) == 1
    [message] = channel.sent
    assert message.to == "+919812345678"
    assert message.text == "Take care!"

    # Idempotent: a second run sends nothing.
    assert send_due_reminders(session_factory=session_factory, channel=channel) == 0
    assert len(channel.sent) == 1

    with session_factory() as session:
        [event] = audit.list_events(
            session, clinic_id=clinic.id, event_type="reminder_sent"
        )
        assert event.payload["kind"] == "follow_up"


def test_future_reminder_not_sent(session_factory, clinic, consented_patient):
    _schedule(session_factory, clinic, consented_patient, minutes_from_now=90)
    channel = FakeChannel()
    assert send_due_reminders(session_factory=session_factory, channel=channel) == 0
    assert channel.sent == []


def test_no_consent_means_no_send(session_factory, clinic):
    with session_factory() as session:
        patient = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164="+919899999999"
        )  # note: no consent record
        reminders.schedule_reminder(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            kind="follow_up",
            payload={"text": "should never go out"},
            send_at=utcnow() - timedelta(minutes=1),
        )
        session.commit()

    channel = FakeChannel()
    assert send_due_reminders(session_factory=session_factory, channel=channel) == 0
    assert channel.sent == []
    with session_factory() as session:
        [event] = audit.list_events(
            session, clinic_id=clinic.id, event_type="reminder_skipped_no_consent"
        )
        assert event.patient_id == patient.id


def test_failed_send_marked_failed_not_retried(session_factory, clinic, consented_patient):
    _schedule(session_factory, clinic, consented_patient, minutes_from_now=-5)
    broken = FakeChannel(fail_sends=True)
    assert send_due_reminders(session_factory=session_factory, channel=broken) == 0

    # failed is terminal in v1 — the next run does not retry.
    ok = FakeChannel()
    assert send_due_reminders(session_factory=session_factory, channel=ok) == 0
    assert ok.sent == []
    with session_factory() as session:
        assert audit.list_events(session, clinic_id=clinic.id, event_type="reminder_failed")


# --- the booking hook (proves the engine against a real caller) ----------------


@pytest.fixture()
def far_slot_clinic(session_factory, clinic):
    """Profile with hours only 3 days out (clinic tz) → every offered slot is
    beyond the 24h reminder lead."""
    day = (datetime.now(ZoneInfo("Asia/Kolkata")) + timedelta(days=3)).date()
    timings = {_DAY_KEYS[day.weekday()]: [["09:00", "13:00"]]}
    with session_factory() as session:
        clinic_profiles.upsert_profile(session, clinic_id=clinic.id, timings=timings)
        session.commit()
    return clinic


def _convo(session_factory, phone="+919812345678"):
    channel = FakeChannel()
    store = InMemoryConversationStore()

    def send(text):
        handle_message(
            channel,
            make_inbound(text, sender=phone),
            session_factory=session_factory,
            store=store,
        )
        return channel.sent[-1].text

    return send


def test_booking_schedules_reminder_and_lifecycle(session_factory, far_slot_clinic):
    clinic = far_slot_clinic
    send = _convo(session_factory)
    # New → Choose another date → the (only) available date → first slot → yes.
    send("Hi"), send("1"), send("1"), send("3"), send("1"), send("1"), send("1")

    from sqlalchemy import select

    from app.models import Appointment, ScheduledReminder

    with session_factory() as session:
        [appt] = session.execute(select(Appointment)).scalars().all()
        [reminder] = reminders.list_for_ref(session, clinic_id=clinic.id, ref_id=appt.id)
        assert reminder.status == "pending"
        assert reminder.kind == "appointment"
        assert ensure_utc(reminder.send_at) == ensure_utc(appt.slot_start) - timedelta(hours=24)
        assert clinic.name in reminder.payload["text"]
        original_reminder_id = reminder.id

    # Reschedule (one upcoming → day picker) → Choose another date → date →
    # a different slot → confirm. Old reminder cancelled, one fresh pending.
    send("1"), send("2"), send("3"), send("1"), send("1"), send("1")
    with session_factory() as session:
        [appt] = session.execute(select(Appointment)).scalars().all()
        rows = reminders.list_for_ref(session, clinic_id=clinic.id, ref_id=appt.id)
        pending = [r for r in rows if r.status == "pending"]
        cancelled = [r for r in rows if r.status == "cancelled"]
        assert len(pending) == 1 and len(cancelled) == 1
        assert cancelled[0].id == original_reminder_id
        assert ensure_utc(pending[0].send_at) == ensure_utc(appt.slot_start) - timedelta(hours=24)

    # Cancel the appointment (one upcoming → confirm) → nothing left pending.
    send("1"), send("3"), send("1")
    with session_factory() as session:
        [appt] = session.execute(select(Appointment)).scalars().all()
        assert appt.status == "cancelled"
        rows = reminders.list_for_ref(session, clinic_id=clinic.id, ref_id=appt.id)
        assert all(r.status == "cancelled" for r in rows)
        events = {e.event_type for e in audit.list_events(session, clinic_id=clinic.id)}
        assert {"reminder_scheduled", "reminder_cancelled"} <= events


def test_past_due_appointment_reminder_actually_sends(session_factory, clinic, consented_patient):
    """End-to-end: an appointment-kind reminder that has come due goes out
    through the channel with the booking text."""
    with session_factory() as session:
        reminders.schedule_reminder(
            session,
            clinic_id=clinic.id,
            patient_id=consented_patient.id,
            kind="appointment",
            payload={"text": "Reminder: your appointment is tomorrow."},
            send_at=utcnow() - timedelta(minutes=1),
        )
        session.commit()
    channel = FakeChannel()
    assert send_due_reminders(session_factory=session_factory, channel=channel) == 1
    assert "appointment" in channel.sent[0].text
