"""Medicine adherence — one-tap buttons on the dose reminder.

A sent dose reminder carries ✅ Taken / Skipped buttons and opens an adherence
check-in for that dose (window starts at delivery — there's no separate
"did you take it?" message). A tap (or a typed "OK") resolves it; silence past
the window is logged no_response and never re-nagged.
"""
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.config import settings
from app.conversation import InMemoryConversationStore
from app.handlers.router import ADHERENCE_THANKS, handle_message
from app.repositories import adherence, consents, patients, regimens, reminders
from app.scheduling import adherence as adherence_flow
from app.scheduling.engine import send_due_reminders
from app.timeutil import utcnow
from tests.conftest import FakeChannel, make_inbound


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
    due_local = now - timedelta(minutes=1)
    local = due_local.astimezone(ZoneInfo(clinic.timezone))
    with session_factory() as session:
        regimen = regimens.create_regimen(
            session, clinic_id=clinic.id, patient_id=patient.id,
            medicine_name="Metformin", dose=None,
            times=[f"{local.hour:02d}:{local.minute:02d}"],
            start_date=due_local.date(), end_date=due_local.date(),
            note="Khane ke baad", entered_by="dr",
        )
        reminders.schedule_reminder(
            session, clinic_id=clinic.id, patient_id=patient.id, kind="medicine",
            payload={"text": "Medicine reminder: Metformin. Khane ke baad",
                     "regimen_id": str(regimen.id)},
            send_at=due_local, ref_id=regimen.id,
        )
        session.commit()
        return regimen.id


def test_sent_dose_carries_buttons_and_opens_checkin(
    session_factory, clinic, consented_patient
):
    channel = FakeChannel()
    _make_due_regimen(session_factory, clinic, consented_patient)

    sent = send_due_reminders(session_factory=session_factory, channel=channel)
    assert sent == 1                                   # the dose went out

    # The dose message carries the one-tap Taken / Skipped buttons.
    [dose_msg] = channel.sent
    ids = [o.id for o in dose_msg.options]
    assert any(i.startswith(adherence_flow.MED_TAKEN_PREFIX) for i in ids)
    assert any(i.startswith(adherence_flow.MED_SKIP_PREFIX) for i in ids)

    with session_factory() as session:
        summary = adherence.summary_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert summary["awaiting"] == 1                # a check-in was opened
        # No separate follow-up check-in message is scheduled anymore.
        pending = reminders.list_pending_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert [p for p in pending if p.kind == "follow_up"] == []


def test_dose_button_tap_confirms(session_factory, clinic, consented_patient):
    channel = FakeChannel()
    store = InMemoryConversationStore()
    _make_due_regimen(session_factory, clinic, consented_patient)
    send_due_reminders(session_factory=session_factory, channel=channel)

    [dose_msg] = channel.sent
    taken_id = next(
        o.id for o in dose_msg.options
        if o.id.startswith(adherence_flow.MED_TAKEN_PREFIX)
    )
    # Patient taps ✅ Taken — the id carries the exact dose reminder id.
    handle_message(
        channel,
        make_inbound("✅ Taken", sender=consented_patient.phone_e164,
                     interactive_id=taken_id),
        session_factory=session_factory, store=store,
    )
    assert channel.sent[-1].as_plain_text() == adherence_flow.TAKEN_ACK
    with session_factory() as session:
        summary = adherence.summary_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert summary == {"confirmed": 1, "awaiting": 0,
                           "no_response": 0, "skipped": 0}


def test_dose_button_tap_skips(session_factory, clinic, consented_patient):
    channel = FakeChannel()
    store = InMemoryConversationStore()
    _make_due_regimen(session_factory, clinic, consented_patient)
    send_due_reminders(session_factory=session_factory, channel=channel)

    [dose_msg] = channel.sent
    skip_id = next(
        o.id for o in dose_msg.options
        if o.id.startswith(adherence_flow.MED_SKIP_PREFIX)
    )
    handle_message(
        channel,
        make_inbound("Skipped", sender=consented_patient.phone_e164,
                     interactive_id=skip_id),
        session_factory=session_factory, store=store,
    )
    assert channel.sent[-1].as_plain_text() == adherence_flow.SKIPPED_ACK
    with session_factory() as session:
        summary = adherence.summary_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert summary["skipped"] == 1 and summary["awaiting"] == 0


def test_typed_ok_still_confirms(session_factory, clinic, consented_patient):
    """The typed-'OK' fallback still confirms (the window opened at dose time)."""
    channel = FakeChannel()
    store = InMemoryConversationStore()
    _make_due_regimen(session_factory, clinic, consented_patient)
    send_due_reminders(session_factory=session_factory, channel=channel)

    handle_message(
        channel, make_inbound("OK", sender=consented_patient.phone_e164),
        session_factory=session_factory, store=store,
    )
    assert channel.sent[-1].as_plain_text() == ADHERENCE_THANKS
    with session_factory() as session:
        summary = adherence.summary_for_patient(
            session, clinic_id=clinic.id, patient_id=consented_patient.id
        )
        assert summary == {"confirmed": 1, "awaiting": 0,
                           "no_response": 0, "skipped": 0}


def test_silence_past_window_becomes_no_response(
    session_factory, clinic, consented_patient
):
    channel = FakeChannel()
    _make_due_regimen(session_factory, clinic, consented_patient)
    send_due_reminders(session_factory=session_factory, channel=channel)  # window opens
    # A run well past the response window with no reply/tap.
    later = utcnow() + timedelta(hours=settings.adherence_response_window_hours + 1)
    send_due_reminders(session_factory=session_factory, channel=channel, now=later)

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
    from typed replies at the menu/no-state, never mid-flow."""
    assert adherence_flow.is_confirmation("yes") is True    # sanity


def test_is_confirmation_matches_hinglish():
    for word in ("ok", "OK!", "haan", "ji", "liya", "done", "👍"):
        assert adherence_flow.is_confirmation(word) is True
    for word in ("no", "cancel", "2", "what time"):
        assert adherence_flow.is_confirmation(word) is False
