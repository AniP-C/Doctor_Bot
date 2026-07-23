"""Session 6 (completed 2026-07-23) acceptance tests.

The booking entry is now a New / Reschedule / Cancel submenu, and every path
picks a day before it shows time slots. Reschedule UPDATES the one row (never a
duplicate) and swaps its reminder; cancel needs an explicit yes and stops the
reminder; a patient with nothing to reschedule is routed to book instead.
"""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.conversation import ConversationState, InMemoryConversationStore
from app.handlers import booking
from app.handlers.router import handle_message
from app.models import Appointment
from app.repositories import appointments, audit, clinic_profiles, patients, reminders
from app.scheduling.slots import generate_slots
from app.timeutil import utcnow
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


def _tap_convo(session_factory, store, phone):
    """Simulate real WhatsApp: a tapped row/button arrives with Body=the title
    and the id separately (interactive_id). Pass ident=None for typed text."""
    channel = FakeChannel()

    def send(title, ident=None):
        handle_message(
            channel,
            make_inbound(title, sender=phone, interactive_id=ident),
            session_factory=session_factory,
            store=store,
        )
        return channel.sent[-1].as_plain_text()

    return send


def _appointments(session_factory):
    with session_factory() as session:
        return session.execute(select(Appointment)).scalars().all()


def _seed_two_appointments(session_factory, clinic, phone):
    """Two upcoming appointments for one patient — the flow now prevents making
    a second through booking, but multiples can exist from prior data, so the
    reschedule/cancel "pick which" branches must still handle them."""
    now = utcnow()
    with session_factory() as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=phone
        )
        for days in (2, 3):
            appointments.create_appointment(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                slot_start=now + timedelta(days=days),
                slot_end=now + timedelta(days=days, minutes=30),
            )
        session.commit()


def _book_far(send, date_choice="3"):
    """Walk the New-appointment flow to a booked appointment on a date a few
    days out (so the 24h reminder always lands in the future). Returns the
    final confirmation text."""
    send("Hi")
    submenu = send("1")
    assert "New appointment" in submenu and "Reschedule existing" in submenu
    day = send("1")                       # New → pick a day
    assert "Choose another date" in day
    dates = send("3")                     # Choose another date → date list
    assert "0. Back to menu" in dates
    slots = send(date_choice)             # pick a date → that day's slots
    assert "0. Back to menu" in slots and "am" in slots or "pm" in slots
    confirm = send("1")                   # first slot → confirm
    assert "confirm?" in confirm and "1. Yes" in confirm
    return send("1")                      # yes → booked


def test_book_appointment_shows_submenu_not_flat_list(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi")
    submenu = send("1")
    # The regression: tapping "Book appointment" must NOT jump to a slot list.
    assert "New appointment" in submenu
    assert "Reschedule existing" in submenu
    assert "Cancel appointment" in submenu
    assert "0. Back to menu" in submenu


def test_new_appointment_day_then_slot_then_confirm(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")

    send("Hi")
    send("1")                              # submenu
    day = send("1")                        # New appointment → day picker
    assert "Today" in day and "Tomorrow" in day and "Choose another date" in day

    slots = send("2")                      # Tomorrow → only that day's slots
    assert "0. Back to menu" in slots

    confirm = send("1")                    # a slot → confirmation BEFORE booking
    assert "confirm?" in confirm
    assert _appointments(session_factory) == []   # nothing booked on a single tap

    done = send("1")                       # confirm
    assert "confirmed" in done
    [appt] = _appointments(session_factory)
    assert appt.status == "booked"

    with session_factory() as session:
        [event] = audit.list_events(
            session, clinic_id=booking_clinic.id, event_type="appointment_booked"
        )
        assert event.payload["appointment_id"] == str(appt.id)


def test_cannot_double_book_when_one_exists(session_factory, booking_clinic):
    """The regression the pilot hit: tapping "New appointment" again must not
    silently create a second active appointment."""
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    _book_far(send, date_choice="3")
    assert len(_appointments(session_factory)) == 1

    send("1")                              # submenu
    blocked = send("1")                    # New appointment (already have one)
    assert "already have an appointment" in blocked
    assert "Reschedule" in blocked and "Cancel" in blocked
    assert len(_appointments(session_factory)) == 1   # no duplicate

    # The guard's reschedule path still updates the one row.
    send("1")                              # Reschedule it
    send("3"), send("4"), send("1")
    done = send("1")
    assert done.startswith("Moved from")
    rows = _appointments(session_factory)
    assert len(rows) == 1 and rows[0].status == "rescheduled"


def test_have_appt_guard_cancel_path(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    _book_far(send, date_choice="3")

    send("1")                              # submenu
    send("1")                              # New → blocked (has one)
    prompt = send("2")                     # Cancel it
    assert "Reply yes to confirm" in prompt
    assert _appointments(session_factory)[0].status == "booked"
    send("1")                              # explicit yes → cancelled
    assert _appointments(session_factory)[0].status == "cancelled"
    # Cancelling drops the patient into the "book a new one?" offer — accept
    # it and book a fresh appointment (now allowed again).
    send("1")                              # yes, book new → day picker
    send("2")                              # Tomorrow → slots
    send("1")                              # first slot → confirm
    done = send("1")                       # confirm
    assert "confirmed" in done
    assert sum(a.status == "booked" for a in _appointments(session_factory)) == 1


def test_interactive_taps_book_end_to_end(session_factory, booking_clinic):
    """Real WhatsApp path: every choice arrives as a tap (Body=title, id in
    interactive_id), not a typed digit. The backend must still persist."""
    store = InMemoryConversationStore()
    send = _tap_convo(session_factory, store, "+919812345678")
    send("Hi")                                   # typed greeting
    send("Book appointment", "1")                # tap main-menu row
    submenu_done = send("New appointment", "1")  # tap submenu row
    assert "Which day" in submenu_done
    send("Tomorrow", "2")                        # tap day
    send("9:00am", "1")                          # tap a slot
    done = send("Yes", "1")                      # tap confirm button
    assert "confirmed" in done
    [appt] = _appointments(session_factory)
    assert appt.status == "booked"


def test_reschedule_updates_same_row_and_swaps_reminder(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")

    _book_far(send, date_choice="3")
    [appt] = _appointments(session_factory)
    original_start = appt.slot_start
    with session_factory() as session:
        [old_reminder] = reminders.pending_for_ref(
            session, clinic_id=booking_clinic.id, ref_id=appt.id
        )

    # Reschedule: one upcoming appointment → straight to the day picker.
    send("1")                              # submenu
    resched = send("2")                    # Reschedule existing
    assert "Rescheduling your appointment" in resched
    send("3")                              # Choose another date
    send("4")                              # a different (further) date
    send("1")                              # first slot
    moved = send("1")                      # confirm
    assert moved.startswith("Moved from")

    # Exactly ONE row, updated in place — never a duplicate.
    rows = _appointments(session_factory)
    assert len(rows) == 1
    appt = rows[0]
    assert appt.status == "rescheduled"
    assert appt.slot_start != original_start

    # Old reminder cancelled, a fresh one scheduled for the new time.
    with session_factory() as session:
        pending = reminders.pending_for_ref(
            session, clinic_id=booking_clinic.id, ref_id=appt.id
        )
        assert len(pending) == 1
        assert pending[0].id != old_reminder.id
        all_for_ref = reminders.list_for_ref(
            session, clinic_id=booking_clinic.id, ref_id=appt.id
        )
        statuses = {r.status for r in all_for_ref}
        assert "cancelled" in statuses     # the old one no longer fires


def test_reschedule_with_multiple_lists_them_first(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi")                             # creates the patient
    _seed_two_appointments(session_factory, booking_clinic, "+919812345678")
    assert len(_appointments(session_factory)) == 2

    send("1")                              # submenu
    listing = send("2")                    # Reschedule → must list which one
    assert "Which appointment" in listing
    assert "1." in listing and "2." in listing

    send("1")                              # pick the first
    send("3")                              # choose another date
    send("5")
    send("1")
    moved = send("1")
    assert moved.startswith("Moved from")
    # Still two rows total, one now rescheduled — no duplicate created.
    rows = _appointments(session_factory)
    assert len(rows) == 2
    assert sum(r.status == "rescheduled" for r in rows) == 1


def test_cancel_requires_explicit_yes_and_stops_reminder(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")

    _book_far(send, date_choice="3")
    [appt] = _appointments(session_factory)
    with session_factory() as session:
        assert reminders.pending_for_ref(
            session, clinic_id=booking_clinic.id, ref_id=appt.id
        )

    send("1")                              # submenu
    prompt = send("3")                     # Cancel → confirmation prompt
    assert "Reply yes to confirm" in prompt
    assert _appointments(session_factory)[0].status == "booked"  # not cancelled yet

    offer = send("1")                      # explicit yes
    assert "has been cancelled" in offer
    assert "book a new appointment" in offer

    [appt] = _appointments(session_factory)
    assert appt.status == "cancelled"
    with session_factory() as session:
        assert reminders.pending_for_ref(
            session, clinic_id=booking_clinic.id, ref_id=appt.id
        ) == []
        events = {
            e.event_type for e in audit.list_events(session, clinic_id=booking_clinic.id)
        }
        assert "appointment_cancelled" in events


def test_cancel_can_be_declined(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    _book_far(send, date_choice="3")

    send("1")                              # submenu
    send("3")                              # Cancel → confirm prompt
    kept = send("0")                       # No, keep it
    assert "keeping your appointment" in kept
    assert _appointments(session_factory)[0].status == "booked"


def test_reschedule_with_no_appointment_offers_new(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi")
    send("1")                              # submenu
    offer = send("2")                      # Reschedule with nothing booked
    assert "don't have an upcoming appointment" in offer
    assert "book a new one" in offer

    day = send("1")                        # accept → routed into the New flow
    assert "Which day works" in day
    # …and the New flow completes normally.
    send("3"), send("3"), send("1")
    done = send("1")
    assert "confirmed" in done
    [appt] = _appointments(session_factory)
    assert appt.status == "booked"


def test_booked_slot_excluded_for_next_patient(session_factory, booking_clinic):
    send_a = _convo(session_factory, InMemoryConversationStore(), "+919812345678")
    _book_far(send_a, date_choice="3")

    send_b = _convo(session_factory, InMemoryConversationStore(), "+919812340000")
    # B picks the same day; the earliest slot A took must be gone.
    send_b("Hi"), send_b("1"), send_b("1"), send_b("3"), send_b("3")
    send_b("1")                            # B's first available slot on that day
    send_b("1")                            # confirm

    a, b = sorted(_appointments(session_factory), key=lambda x: x.created_at)
    assert a.slot_start != b.slot_start    # no double-booking


def test_confirm_race_reoffers_slots(session_factory, booking_clinic):
    # A books an appointment.
    send_a = _convo(session_factory, InMemoryConversationStore(), "+919812345678")
    _book_far(send_a, date_choice="3")
    [appt_a] = _appointments(session_factory)

    # B is already at the confirm step for that SAME slot (crafted state).
    store_b = InMemoryConversationStore()
    send_b = _convo(session_factory, store_b, "+919812340000")
    send_b("Hi")
    from app.timeutil import ensure_utc

    chosen_iso = ensure_utc(appt_a.slot_start).isoformat()
    store_b.set(
        booking_clinic.id,
        "+919812340000",
        ConversationState(
            booking.BOOKING_CONFIRM,
            {
                "mode": "book",
                "chosen": chosen_iso,
                "day": ensure_utc(appt_a.slot_start)
                .astimezone(__import__("zoneinfo").ZoneInfo(booking_clinic.timezone))
                .date()
                .isoformat(),
                "page": 0,
                "slots": [chosen_iso],
            },
        ),
    )
    reply = send_b("1")
    assert booking.SLOT_TAKEN_TEXT.split(":")[0] in reply  # re-offered, not booked
    assert len(_appointments(session_factory)) == 1


def test_back_to_menu_escapes_at_each_step(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi")
    # From the submenu.
    send("1")
    assert send("0") == booking.BACK_TO_MENU_TEXT
    # From the day picker.
    send("1"), send("1")
    assert send("0") == booking.BACK_TO_MENU_TEXT
    # From the slot list.
    send("1"), send("1"), send("2")
    assert send("0") == booking.BACK_TO_MENU_TEXT
    assert _appointments(session_factory) == []


def test_invalid_slot_choice_reprompts(session_factory, booking_clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi"), send("1"), send("1"), send("2")   # to the slot list
    reprompt = send("99")
    assert "one of these slots" in reprompt
    assert _appointments(session_factory) == []


def test_no_profile_means_booking_unavailable(session_factory, clinic):
    store = InMemoryConversationStore()
    send = _convo(session_factory, store, "+919812345678")
    send("Hi")
    send("1")                              # submenu still opens
    assert send("1") == booking.BOOKING_UNAVAILABLE_TEXT   # New → no bookable hours
