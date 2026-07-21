"""Session 6 acceptance tests: book end-to-end via numbered replies, get a
confirmation, come back and reschedule/cancel — DB correct at every step.
"""
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.conversation import ConversationState, InMemoryConversationStore
from app.handlers import booking
from app.handlers.router import handle_message
from app.models import Appointment
from app.repositories import audit, clinic_profiles
from app.scheduling.slots import generate_slots
from tests.conftest import FakeChannel, make_inbound

ALL_DAY = {
    day: [["00:00", "23:30"]]
    for day in ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
}


# --- slot generation (pure) ---------------------------------------------------


def test_slots_respect_hours_split_shifts_and_limit():
    timings = {"mon": [["09:00", "10:00"], ["17:00", "18:00"]]}
    start = datetime(2026, 7, 12, 0, 0, tzinfo=timezone.utc)  # a Sunday, UTC clinic
    slots = generate_slots(timings, "UTC", start_from=start, days=7, limit=10)
    assert [s.isoformat() for s in slots] == [
        "2026-07-13T09:00:00+00:00",
        "2026-07-13T09:30:00+00:00",
        "2026-07-13T17:00:00+00:00",
        "2026-07-13T17:30:00+00:00",
    ]


def test_slots_skip_past_and_excluded():
    timings = {"mon": [["09:00", "11:00"]]}
    start = datetime(2026, 7, 13, 9, 10, tzinfo=timezone.utc)  # Monday 09:10
    taken = {datetime(2026, 7, 13, 10, 0, tzinfo=timezone.utc)}
    slots = generate_slots(timings, "UTC", start_from=start, days=1, limit=10, exclude=taken)
    assert [s.isoformat() for s in slots] == [
        "2026-07-13T09:30:00+00:00",  # 09:00 is past, 10:00 is taken
        "2026-07-13T10:30:00+00:00",
    ]


def test_slots_convert_clinic_timezone_to_utc():
    timings = {"mon": [["09:00", "10:00"]]}  # 9-10am IST
    start = datetime(2026, 7, 12, 20, 0, tzinfo=timezone.utc)  # Mon 01:30 IST
    slots = generate_slots(timings, "Asia/Kolkata", start_from=start, days=1, limit=10)
    assert [s.isoformat() for s in slots] == [
        "2026-07-13T03:30:00+00:00",  # 09:00 IST
        "2026-07-13T04:00:00+00:00",  # 09:30 IST
    ]


# --- flow through the router ---------------------------------------------------


@pytest.fixture()
def booking_clinic(session_factory, clinic):
    with session_factory() as session:
        clinic_profiles.upsert_profile(session, clinic_id=clinic.id, timings=ALL_DAY)
        session.commit()
    return clinic


def _convo(session_factory, store, phone):
    channel = FakeChannel()

    def send(text, message_id="SM1"):
        handle_message(
            channel,
            make_inbound(text, sender=phone, message_id=message_id),
            session_factory=session_factory,
            store=store,
        )
        return channel.sent[-1].as_plain_text()

    return send


def _appointments(session_factory):
    with session_factory() as session:
        return session.execute(select(Appointment)).scalars().all()


def test_book_end_to_end(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")

    send("Hi")
    slot_list = send("1")
    assert "1." in slot_list and "0. Back to menu" in slot_list

    confirm = send("1")
    assert confirm.startswith("Book ") and "1. Yes" in confirm

    done = send("1")
    assert "confirmed" in done

    [appt] = _appointments(session_factory)
    assert appt.status == "booked"
    with session_factory() as session:
        [event] = audit.list_events(
            session, clinic_id=booking_clinic.id, event_type="appointment_booked"
        )
        assert event.payload["appointment_id"] == str(appt.id)


def test_reschedule_and_cancel(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi"), send("1"), send("1"), send("1")          # book slot #1
    [appt] = _appointments(session_factory)
    original_start = appt.slot_start

    manage = send("1")                                   # item 1 again → manage
    assert "already have an appointment" in manage

    pick = send("1")                                     # reschedule → slot list
    assert "Pick a new slot" in pick
    send("2")                                            # choose another slot
    done = send("1")                                     # confirm
    assert "Rescheduled" in done

    [appt] = _appointments(session_factory)
    assert appt.status == "rescheduled"
    assert appt.slot_start != original_start

    send("1")                                            # manage again
    cancelled = send("2")                                # cancel it
    assert "has been cancelled" in cancelled
    [appt] = _appointments(session_factory)
    assert appt.status == "cancelled"

    with session_factory() as session:
        events = {
            e.event_type for e in audit.list_events(session, clinic_id=booking_clinic.id)
        }
        assert {
            "appointment_booked",
            "appointment_rescheduled",
            "appointment_cancelled",
        } <= events


def test_booked_slot_excluded_for_next_patient(session_factory, booking_clinic):
    send_a = _convo(session_factory, InMemoryConversationStore(), "+919812345678")
    send_a("Hi"), send_a("1"), send_a("1"), send_a("1")  # A books slot #1

    send_b = _convo(session_factory, InMemoryConversationStore(), "+919812340000")
    send_b("Hi"), send_b("1"), send_b("1")
    send_b("1")                                          # B books what B saw as #1

    a, b = sorted(_appointments(session_factory), key=lambda x: x.created_at)
    assert a.slot_start != b.slot_start                  # no double-booking


def test_confirm_race_reoffers_slots(session_factory, booking_clinic):
    # A books the first slot.
    send_a = _convo(session_factory, InMemoryConversationStore(), "+919812345678")
    send_a("Hi"), send_a("1"), send_a("1"), send_a("1")
    [appt_a] = _appointments(session_factory)

    # B is already at the confirm step for that SAME slot (crafted state).
    store_b = InMemoryConversationStore()
    send_b = _convo(session_factory, store_b, "+919812340000")
    send_b("Hi")
    from app.timeutil import ensure_utc

    store_b.set(
        booking_clinic.id,
        "+919812340000",
        ConversationState(
            booking.BOOKING_CONFIRM,
            {"mode": "book", "chosen": ensure_utc(appt_a.slot_start).isoformat(), "slots": []},
        ),
    )
    reply = send_b("1")
    assert booking.SLOT_TAKEN_TEXT.split(":")[0] in reply  # re-offered, not booked
    assert len(_appointments(session_factory)) == 1


def test_zero_backs_out_and_invalid_reprompts(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi")
    send("1")
    reprompt = send("99")
    assert "one of these slots" in reprompt
    out = send("0")
    assert out == booking.BACK_TO_MENU_TEXT
    assert _appointments(session_factory) == []


def test_no_profile_means_booking_unavailable(session_factory, clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi")
    assert send("1") == booking.BOOKING_UNAVAILABLE_TEXT
