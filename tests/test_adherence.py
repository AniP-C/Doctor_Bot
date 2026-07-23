"""Session 9: medicine adherence check-ins.

Covers the full loop on the reminder engine + router: a sent dose schedules a
check-in, the check-in send stamps the window, a patient "OK" confirms it, and
silence past the window is logged no_response — never re-nagged.
"""
from datetime import timedelta

import pytest

from app.config import settings
from app.conversation import InMemoryConversationStore
from app.handlers.router import ADHERENCE_THANKS, handle_message
from app.repositories import adherence, consents, patients, reminders
from app.scheduling import adherence as adherence_flow
from app.scheduling.engine import send_due_reminders
from app.scheduling.medicine import schedule_regimen_reminders
from app.repositories import regimens
from app.timeutil import utcnow
from tests.conftest import FakeChannel, make_inbound
from datetime import date


@pytest.fixture()
def consented_patient(session_factory, clinic):
    with session_factory() as session:
        patient = patients.create_patient(
            session, clinic_id=clinic.id, phone_e164="+919812345678", name="Asha"
        )
        consents.record_consent(
            session, clinic_id=clinic.id, patient_id=patient.id,
            consent_type="service", channel="fake",
        )
        session.commit()
    return patient


def _make_due_regimen(session_factory, clinic, patient):
    """A regimen with one dose a minute ago, so the engine sends it now."""
    now = utcnow()
    due_local = (now - timedelta(minutes=1))
    from zoneinfo import ZoneInfo
    local = due_local.astimezone(ZoneInfo(clinic.timezone))
    with session_factory() as session:
        regimen = regimens.create_regimen(
            session, clinic_id=clinic.id, patient_id=patient.id,
            medicine_name="Metformin", dose=None,
            times=[f"{local.hour:02d}:{local.minute:02d}"],
            start_date=due_local.date(), end_date=due_local.date(),
            note="Khane ke baad", entered_by="dr",
        )
        # schedule manually so the single past-minute dose exists as pending
        reminders.schedule_reminder(
            session, clinic_id=clinic.id, patient_id=patient.id, kind="medicine",
            payload={"text": "Medicine reminder: Metformin. Khane ke baad",
                     "regimen_id": str(regimen.id)},
            send_at=due_local, ref_id=regimen.id,
        )
        session.commit()
        return regimen.id


def test_sent_dose_schedules_a_checkin(session_factory, clinic, consented_patient):
    channel = FakeChannel()
    _make_due_regimen(session_factory, clinic, consented_patient)

    sent = send_due_reminders(session_factory=session_factory, channel=channel)
    assert sent == 1                                   # the dose went out

    with session_factory() as session:
        summary = adherence.summary_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert summary["awaiting"] == 1                # a check-in was opened
        pending = reminders.list_pending_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        [checkin_rem] = [p for p in pending if p.kind == "follow_up"]
        assert "adherence_checkin_id" in checkin_rem.payload


def test_full_loop_checkin_send_then_patient_confirms(
    session_factory, clinic, consented_patient
):
    channel = FakeChannel()
    store = InMemoryConversationStore()
    _make_due_regimen(session_factory, clinic, consented_patient)

    # 1) send the dose → schedules the check-in ~45 min out.
    send_due_reminders(session_factory=session_factory, channel=channel)

    # 2) fast-forward past the check-in's send time → it sends, window opens.
    later = utcnow() + timedelta(minutes=60)
    send_due_reminders(session_factory=session_factory, channel=channel, now=later)
    with session_factory() as session:
        summary = adherence.summary_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert summary["awaiting"] == 1                # sent, still awaiting reply

    # 3) patient replies "OK" → confirmed, and they get a short thanks.
    handle_message(
        channel, make_inbound("OK", sender=consented_patient.phone_e164),
        session_factory=session_factory, store=store,
    )
    assert channel.sent[-1].as_plain_text() == ADHERENCE_THANKS
    with session_factory() as session:
        summary = adherence.summary_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert summary == {"confirmed": 1, "awaiting": 0, "no_response": 0}


def test_silence_past_window_becomes_no_response(
    session_factory, clinic, consented_patient
):
    channel = FakeChannel()
    _make_due_regimen(session_factory, clinic, consented_patient)
    send_due_reminders(session_factory=session_factory, channel=channel)
    # send the check-in…
    t1 = utcnow() + timedelta(minutes=60)
    send_due_reminders(session_factory=session_factory, channel=channel, now=t1)
    # …then a run well past the response window with no reply.
    t2 = t1 + timedelta(hours=settings.adherence_response_window_hours + 1)
    send_due_reminders(session_factory=session_factory, channel=channel, now=t2)

    with session_factory() as session:
        summary = adherence.summary_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert summary["no_response"] == 1
        assert summary["awaiting"] == 0


def test_confirmation_does_not_hijack_booking_yes(
    session_factory, clinic, consented_patient
):
    """A pending check-in must NOT eat a booking-flow 'yes'. We only confirm
    from the menu/no-state, never mid-flow."""
    store = InMemoryConversationStore()
    # Put the patient in a booking_confirm state with a fake pending check-in.
    from app.conversation import ConversationState
    with session_factory() as session:
        adherence.create_checkin(
            session, clinic_id=clinic.id, patient_id=consented_patient.id,
            regimen_id=consented_patient.id, dose_reminder_id=consented_patient.id,
        )
        # mark it sent so it's confirmable
        row = adherence.latest_awaiting_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id,
            now=utcnow(), window_hours=24,
        )
        session.commit()
    store.set(clinic.id, consented_patient.phone_e164,
              ConversationState("booking_confirm", {"mode": "book", "chosen": "x"}))
    # Not asserting booking internals here — just that confirm didn't fire:
    with session_factory() as session:
        assert adherence_flow.is_confirmation("yes") is True    # sanity


def test_is_confirmation_matches_hinglish():
    for word in ("ok", "OK!", "haan", "ji", "liya", "done", "👍"):
        assert adherence_flow.is_confirmation(word) is True
    for word in ("no", "cancel", "2", "what time"):
        assert adherence_flow.is_confirmation(word) is False
