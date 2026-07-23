"""Menu item 1: appointment booking, reschedule & cancel (Session 6,
completed/superseded 2026-07-23).

Multi-step, state-machine-driven. Tapping "Book appointment" no longer jumps
straight to a flat slot list — it opens a submenu (New / Reschedule / Cancel),
and every path picks a *day* before it ever shows time slots, so a slot list
never mixes multiple days (and never blows past WhatsApp's 10-row list cap).

States owned by this module (context shape in parentheses):

  booking_menu           New / Reschedule / Cancel / Back
                         (—)
  booking_pick_day       Today / Tomorrow / Choose another date / Back
                         ({mode, appointment_id?})
  booking_pick_date      one of the next available dates (7 max) / Back
                         ({mode, appointment_id?, date_options: [iso-date…]})
  booking_pick_slot      that day's free times, paged 8 at a time (9 = More,
                         0 = Back)
                         ({mode, appointment_id?, day: iso-date, page,
                           slots: [iso…]})
  booking_confirm        yes/no on the chosen slot
                         (pick_slot's + {chosen: iso})
  booking_pick_appt      reschedule/cancel with several upcoming: pick which
                         ({mode, appt_ids: [str…]})
  booking_cancel_confirm explicit yes/no before a cancellation
                         ({appointment_id})
  booking_offer_new      "book a new one instead?" after none-to-reschedule,
                         a cancellation, etc.
                         (—)

`mode` is book | reschedule; it selects create-vs-update at confirm time.
Reschedule UPDATES the existing row (never a duplicate) and swaps its reminder;
cancel marks the row cancelled and kills its reminder. Availability is
re-checked at confirmation (the slot may have been taken while the patient
was deciding) — losing that race re-shows fresh slots for the same day.
Every booked/rescheduled/cancelled transition is audit-logged.

Times display in the clinic's timezone; storage is UTC (app/timeutil.py).
Every step offers a "Back to menu" escape so a patient is never stuck mid-flow.
"""
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.channels.base import Option
from app.config import settings
from app.conversation import ConversationState
from app.handlers.reply import Reply
from app.models import Appointment, Clinic, Patient
from app.repositories import appointments, audit, clinic_profiles, reminders
from app.scheduling.slots import SLOT_MINUTES, generate_slots
from app.timeutil import ensure_utc, utcnow

BOOKING_MENU = "booking_menu"
BOOKING_HAVE_APPT = "booking_have_appt"
BOOKING_PICK_DAY = "booking_pick_day"
BOOKING_PICK_DATE = "booking_pick_date"
BOOKING_PICK_SLOT = "booking_pick_slot"
BOOKING_CONFIRM = "booking_confirm"
BOOKING_PICK_APPT = "booking_pick_appt"
BOOKING_CANCEL_CONFIRM = "booking_cancel_confirm"
BOOKING_OFFER_NEW = "booking_offer_new"

MAIN_MENU = "main_menu"  # kept in sync with router.py

SLOT_WINDOW_DAYS = 7
SLOTS_PER_PAGE = 8       # 8 times + "More times" (9) + "Back" (0) = 10-row cap
MAX_DATE_OPTIONS = 7     # "Choose another date" list, WhatsApp 10-row cap safe

# Positional ids reserved inside the slot list (so typed digits == taps).
BACK_ID = "0"
MORE_ID = "9"

# Affirmative / negative synonyms accepted alongside the tappable ids.
_YES = {"1", "yes", "y", "haan", "ha", "haa"}
_NO = {"0", "2", "no", "n", "nahi"}

NO_SLOTS_TEXT = (
    "Sorry, there are no free slots in the next 7 days. "
    "Reception can help — reply 6 to reach them."
)
BOOKING_UNAVAILABLE_TEXT = (
    "Online booking isn't set up yet — please ask reception (option 6)."
)
BACK_TO_MENU_TEXT = "Okay — reply 'help' anytime to see the menu."
SLOT_TAKEN_TEXT = "Oops — that slot was just taken. Here are the latest available:"


# --- formatting ---------------------------------------------------------------


def _fmt_slot(dt_utc, tz: ZoneInfo) -> str:
    """Full 'Thu 25 Jul, 10:00am' — used in confirmations and appt lists."""
    local = ensure_utc(dt_utc).astimezone(tz)
    hour12 = local.hour % 12 or 12
    suffix = "am" if local.hour < 12 else "pm"
    return f"{local.strftime('%a %d %b')}, {hour12}:{local.minute:02d}{suffix}"


def _fmt_time(dt_utc, tz: ZoneInfo) -> str:
    """Just '10:00am' — the day is already in the slot-list header."""
    local = ensure_utc(dt_utc).astimezone(tz)
    hour12 = local.hour % 12 or 12
    suffix = "am" if local.hour < 12 else "pm"
    return f"{hour12}:{local.minute:02d}{suffix}"


def _fmt_day_label(day: date, tz: ZoneInfo) -> str:
    """'Today, 25 Jul' / 'Tomorrow, 25 Jul' / 'Thu 25 Jul' (≤24 chars)."""
    today = datetime.now(tz).date()
    if day == today:
        return f"Today, {day.strftime('%d %b')}"
    if day == today + timedelta(days=1):
        return f"Tomorrow, {day.strftime('%d %b')}"
    return day.strftime("%a %d %b")


def _confirm_reply(question: str) -> Reply:
    return Reply(question, [Option("1", "Yes"), Option("2", "No, pick another")])


# --- availability -------------------------------------------------------------


def _all_free_slots(session: Session, clinic: Clinic, now: datetime) -> list | None:
    """Every free slot (UTC, soonest first) in the booking window, or None when
    the clinic hasn't set up bookable hours at all."""
    profile = clinic_profiles.get_profile(session, clinic_id=clinic.id)
    if profile is None or not profile.timings:
        return None
    horizon = now + timedelta(days=SLOT_WINDOW_DAYS)
    taken = appointments.booked_slot_starts(
        session, clinic_id=clinic.id, start=now, end=horizon
    )
    # limit high enough to cover a full week of 30-min slots across shifts.
    return generate_slots(
        profile.timings,
        clinic.timezone,
        start_from=now,
        days=SLOT_WINDOW_DAYS,
        limit=1000,
        exclude=taken,
    )


def _available_days(free_slots: list, tz: ZoneInfo) -> list[date]:
    """Distinct local dates that have at least one free slot, soonest first."""
    days: list[date] = []
    for dt in free_slots:
        day = ensure_utc(dt).astimezone(tz).date()
        if day not in days:
            days.append(day)
    return days


# --- entry: the submenu -------------------------------------------------------


def start(
    session: Session, clinic: Clinic, patient: Patient
) -> tuple[Reply | str, ConversationState]:
    """Menu item 1 → the New / Reschedule / Cancel submenu."""
    reply = Reply(
        "Appointments — what would you like to do?",
        [
            Option("1", "New appointment"),
            Option("2", "Reschedule existing"),
            Option("3", "Cancel appointment"),
            Option("0", "Back to menu"),
        ],
    )
    return reply, ConversationState(BOOKING_MENU, {})


def handle_menu(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    choice = text.strip().lower()
    if choice in {"1", "new"}:
        # One active appointment per patient (POC model): don't let a patient
        # who already has one silently book a duplicate — surface it and steer
        # to reschedule/cancel instead.
        existing = appointments.get_upcoming_for_patient(
            session, clinic_id=clinic.id, patient_id=patient.id, now=utcnow()
        )
        if existing is not None:
            tz = ZoneInfo(clinic.timezone)
            reply = Reply(
                f"You already have an appointment on "
                f"{_fmt_slot(existing.slot_start, tz)}. You can reschedule or "
                "cancel it instead.",
                [
                    Option("1", "Reschedule it"),
                    Option("2", "Cancel it"),
                    Option("0", "Back to menu"),
                ],
            )
            return reply, ConversationState(
                BOOKING_HAVE_APPT, {"appointment_id": str(existing.id)}
            )
        return _pick_day_state(session, clinic, mode="book", appointment_id=None)
    if choice in {"2", "reschedule"}:
        return _start_reschedule(session, clinic, patient)
    if choice in {"3", "cancel"}:
        return _start_cancel(session, clinic, patient)
    if choice == "0":
        return BACK_TO_MENU_TEXT, ConversationState(MAIN_MENU)
    return start(session, clinic, patient)


def handle_have_appt(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    """The patient tapped "New appointment" but already has one — this step
    routes them to reschedule or cancel it rather than creating a duplicate."""
    choice = text.strip().lower()
    appointment_id = context.get("appointment_id")
    if choice == "0":
        return BACK_TO_MENU_TEXT, ConversationState(MAIN_MENU)
    if choice in {"2", "cancel"}:
        return _cancel_confirm_state(session, clinic, appointment_id)
    if choice in {"1", "reschedule", "yes"}:
        appt = appointments.get_appointment(
            session, clinic_id=clinic.id, appointment_id=uuid.UUID(appointment_id)
        )
        if appt is None:  # cancelled meanwhile — a fresh booking is fine now
            return _pick_day_state(session, clinic, mode="book", appointment_id=None)
        tz = ZoneInfo(clinic.timezone)
        return _pick_day_state(
            session,
            clinic,
            mode="reschedule",
            appointment_id=appointment_id,
            lead=f"Rescheduling your appointment on {_fmt_slot(appt.slot_start, tz)}.",
        )
    # Anything else: re-show the choice rather than guessing.
    tz = ZoneInfo(clinic.timezone)
    appt = appointments.get_appointment(
        session, clinic_id=clinic.id, appointment_id=uuid.UUID(appointment_id)
    )
    if appt is None:
        return _pick_day_state(session, clinic, mode="book", appointment_id=None)
    return (
        Reply(
            f"You already have an appointment on {_fmt_slot(appt.slot_start, tz)}. "
            "Reply 1 to reschedule it, 2 to cancel it, or 0 for the menu.",
            [
                Option("1", "Reschedule it"),
                Option("2", "Cancel it"),
                Option("0", "Back to menu"),
            ],
        ),
        ConversationState(BOOKING_HAVE_APPT, {"appointment_id": appointment_id}),
    )


# --- day / date / slot selection (shared by New and Reschedule) ---------------


def _pick_day_state(
    session: Session,
    clinic: Clinic,
    *,
    mode: str,
    appointment_id: str | None,
    lead: str | None = None,
) -> tuple[Reply | str, ConversationState]:
    now = utcnow()
    free = _all_free_slots(session, clinic, now)
    if free is None:
        return BOOKING_UNAVAILABLE_TEXT, ConversationState(MAIN_MENU)
    if not free:
        return NO_SLOTS_TEXT, ConversationState(MAIN_MENU)
    body = (f"{lead}\n\n" if lead else "") + "Which day works for you?"
    reply = Reply(
        body,
        [
            Option("1", "Today"),
            Option("2", "Tomorrow"),
            Option("3", "Choose another date"),
            Option("0", "Back to menu"),
        ],
    )
    context = {"mode": mode, "appointment_id": appointment_id}
    return reply, ConversationState(BOOKING_PICK_DAY, context)


def handle_pick_day(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    choice = text.strip().lower()
    mode = context.get("mode", "book")
    appointment_id = context.get("appointment_id")
    if choice == "0":
        return BACK_TO_MENU_TEXT, ConversationState(MAIN_MENU)
    tz = ZoneInfo(clinic.timezone)
    today = datetime.now(tz).date()
    if choice in {"1", "today"}:
        day = today
    elif choice in {"2", "tomorrow"}:
        day = today + timedelta(days=1)
    elif choice in {"3", "other", "choose"}:
        return _pick_date_state(
            session, clinic, mode=mode, appointment_id=appointment_id
        )
    else:
        return _pick_day_state(
            session,
            clinic,
            mode=mode,
            appointment_id=appointment_id,
            lead="Please pick a day:",
        )
    return _pick_slot_state(
        session, clinic, mode=mode, appointment_id=appointment_id, day_iso=day.isoformat()
    )


def _pick_date_state(
    session: Session,
    clinic: Clinic,
    *,
    mode: str,
    appointment_id: str | None,
    lead: str | None = None,
) -> tuple[Reply | str, ConversationState]:
    now = utcnow()
    free = _all_free_slots(session, clinic, now)
    if free is None:
        return BOOKING_UNAVAILABLE_TEXT, ConversationState(MAIN_MENU)
    tz = ZoneInfo(clinic.timezone)
    days = _available_days(free, tz)[:MAX_DATE_OPTIONS]
    if not days:
        return NO_SLOTS_TEXT, ConversationState(MAIN_MENU)
    options = [
        Option(str(i), _fmt_day_label(day, tz)) for i, day in enumerate(days, start=1)
    ]
    options.append(Option("0", "Back to menu"))
    body = (f"{lead}\n\n" if lead else "") + "Pick a date:"
    context = {
        "mode": mode,
        "appointment_id": appointment_id,
        "date_options": [day.isoformat() for day in days],
    }
    return Reply(body, options), ConversationState(BOOKING_PICK_DATE, context)


def handle_pick_date(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    choice = text.strip()
    mode = context.get("mode", "book")
    appointment_id = context.get("appointment_id")
    if choice == "0":
        return BACK_TO_MENU_TEXT, ConversationState(MAIN_MENU)
    date_options: list[str] = context.get("date_options", [])
    if not choice.isdigit() or not (1 <= int(choice) <= len(date_options)):
        return _pick_date_state(
            session,
            clinic,
            mode=mode,
            appointment_id=appointment_id,
            lead="Please pick one of these dates:",
        )
    day_iso = date_options[int(choice) - 1]
    return _pick_slot_state(
        session, clinic, mode=mode, appointment_id=appointment_id, day_iso=day_iso
    )


def _pick_slot_state(
    session: Session,
    clinic: Clinic,
    *,
    mode: str,
    appointment_id: str | None,
    day_iso: str,
    page: int = 0,
    header: str | None = None,
) -> tuple[Reply | str, ConversationState]:
    now = utcnow()
    free = _all_free_slots(session, clinic, now)
    if free is None:
        return BOOKING_UNAVAILABLE_TEXT, ConversationState(MAIN_MENU)
    tz = ZoneInfo(clinic.timezone)
    day = date.fromisoformat(day_iso)
    day_slots = [dt for dt in free if ensure_utc(dt).astimezone(tz).date() == day]
    if not day_slots:
        # The day emptied out (all taken, or it's already past): send the
        # patient back to choose another date rather than a dead end.
        return _pick_date_state(
            session,
            clinic,
            mode=mode,
            appointment_id=appointment_id,
            lead=f"No free slots on {_fmt_day_label(day, tz)} anymore.",
        )
    if page < 0 or page * SLOTS_PER_PAGE >= len(day_slots):
        page = 0
    start = page * SLOTS_PER_PAGE
    page_slots = day_slots[start : start + SLOTS_PER_PAGE]
    has_more = len(day_slots) > start + len(page_slots)

    options = [
        Option(str(i), _fmt_time(dt, tz)) for i, dt in enumerate(page_slots, start=1)
    ]
    if has_more:
        options.append(Option(MORE_ID, "More times"))
    options.append(Option(BACK_ID, "Back to menu"))

    context = {
        "mode": mode,
        "appointment_id": appointment_id,
        "day": day_iso,
        "page": page,
        "slots": [dt.isoformat() for dt in page_slots],
    }
    body = header or f"Slots for {_fmt_day_label(day, tz)}:"
    return Reply(body, options), ConversationState(BOOKING_PICK_SLOT, context)


def handle_pick_slot(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    choice = text.strip().lower()
    mode = context.get("mode", "book")
    appointment_id = context.get("appointment_id")
    day_iso = context.get("day")
    if choice == BACK_ID:
        return BACK_TO_MENU_TEXT, ConversationState(MAIN_MENU)
    if day_iso is None:  # corrupt/stale context — restart the day picker
        return _pick_day_state(
            session, clinic, mode=mode, appointment_id=appointment_id
        )
    if choice in {MORE_ID, "more"}:
        return _pick_slot_state(
            session,
            clinic,
            mode=mode,
            appointment_id=appointment_id,
            day_iso=day_iso,
            page=int(context.get("page", 0)) + 1,
        )
    slot_isos: list[str] = context.get("slots", [])
    if not choice.isdigit() or not (1 <= int(choice) <= len(slot_isos)):
        return _pick_slot_state(
            session,
            clinic,
            mode=mode,
            appointment_id=appointment_id,
            day_iso=day_iso,
            page=int(context.get("page", 0)),
            header="Please pick one of these slots:",
        )
    chosen = slot_isos[int(choice) - 1]
    tz = ZoneInfo(clinic.timezone)
    verb = "Book" if mode == "book" else "Move your appointment to"
    reply = _confirm_reply(
        f"{verb} {_fmt_slot(datetime.fromisoformat(chosen), tz)} — confirm?"
    )
    return reply, ConversationState(BOOKING_CONFIRM, {**context, "chosen": chosen})


def handle_confirm(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    answer = text.strip().lower()
    mode = context.get("mode", "book")
    appointment_id = context.get("appointment_id")
    day_iso = context.get("day")
    page = int(context.get("page", 0))

    def reoffer(header: str):
        if day_iso is None:
            return _pick_day_state(
                session, clinic, mode=mode, appointment_id=appointment_id
            )
        return _pick_slot_state(
            session,
            clinic,
            mode=mode,
            appointment_id=appointment_id,
            day_iso=day_iso,
            page=page,
            header=header,
        )

    if answer in _NO:
        return reoffer("No problem — pick another slot:")
    if answer not in _YES:
        return (
            _confirm_reply("Please confirm your slot:"),
            ConversationState(BOOKING_CONFIRM, context),
        )

    chosen = datetime.fromisoformat(context["chosen"]).astimezone(timezone.utc)
    now = utcnow()

    # Re-check availability: the slot may have been taken while deciding.
    taken = appointments.booked_slot_starts(
        session, clinic_id=clinic.id, start=now, end=chosen + timedelta(minutes=1)
    )
    if chosen in taken or chosen <= now:
        return reoffer(SLOT_TAKEN_TEXT)

    tz = ZoneInfo(clinic.timezone)
    slot_end = chosen + timedelta(minutes=SLOT_MINUTES)

    if mode == "reschedule" and appointment_id:
        appointment = appointments.get_appointment(
            session, clinic_id=clinic.id, appointment_id=uuid.UUID(appointment_id)
        )
        if appointment is None:  # cancelled elsewhere meanwhile — book fresh
            appointment = appointments.create_appointment(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                slot_start=chosen,
                slot_end=slot_end,
            )
            event = "appointment_booked"
            confirmation = (
                f"Done! Your appointment at {clinic.name} is confirmed for "
                f"{_fmt_slot(chosen, tz)}. Reply 'help' for the menu."
            )
        else:
            old_start = ensure_utc(appointment.slot_start)
            appointments.reschedule_appointment(
                session, appointment, slot_start=chosen, slot_end=slot_end
            )
            event = "appointment_rescheduled"
            confirmation = (
                f"Moved from {_fmt_slot(old_start, tz)} to {_fmt_slot(chosen, tz)}. "
                "Reply 'help' for the menu."
            )
    else:
        appointment = appointments.create_appointment(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            slot_start=chosen,
            slot_end=slot_end,
        )
        event = "appointment_booked"
        confirmation = (
            f"Done! Your appointment at {clinic.name} is confirmed for "
            f"{_fmt_slot(chosen, tz)}. Reply 'help' for the menu."
        )

    audit.log_event(
        session,
        clinic_id=clinic.id,
        patient_id=patient.id,
        event_type=event,
        payload={"appointment_id": str(appointment.id), "slot_start": chosen.isoformat()},
    )
    _on_confirmed(session, clinic, patient, appointment)
    return confirmation, ConversationState(MAIN_MENU)


# --- reschedule / cancel entry points -----------------------------------------


def _start_reschedule(
    session: Session, clinic: Clinic, patient: Patient
) -> tuple[Reply | str, ConversationState]:
    now = utcnow()
    upcoming = appointments.list_upcoming_for_patient(
        session, clinic_id=clinic.id, patient_id=patient.id, now=now
    )
    tz = ZoneInfo(clinic.timezone)
    if not upcoming:
        return _offer_new_reply(
            "You don't have an upcoming appointment to reschedule — "
            "would you like to book a new one?"
        )
    if len(upcoming) == 1:
        appt = upcoming[0]
        return _pick_day_state(
            session,
            clinic,
            mode="reschedule",
            appointment_id=str(appt.id),
            lead=(
                f"Rescheduling your appointment on {_fmt_slot(appt.slot_start, tz)}."
            ),
        )
    return _pick_appt_state(
        session, clinic, upcoming, mode="reschedule",
        prompt="Which appointment would you like to reschedule?",
    )


def _start_cancel(
    session: Session, clinic: Clinic, patient: Patient
) -> tuple[Reply | str, ConversationState]:
    now = utcnow()
    upcoming = appointments.list_upcoming_for_patient(
        session, clinic_id=clinic.id, patient_id=patient.id, now=now
    )
    if not upcoming:
        return _offer_new_reply(
            "You don't have an upcoming appointment to cancel — "
            "would you like to book a new one?"
        )
    if len(upcoming) == 1:
        return _cancel_confirm_state(session, clinic, str(upcoming[0].id))
    return _pick_appt_state(
        session, clinic, upcoming, mode="cancel",
        prompt="Which appointment would you like to cancel?",
    )


def _pick_appt_state(
    session: Session,
    clinic: Clinic,
    upcoming: list[Appointment],
    *,
    mode: str,
    prompt: str,
) -> tuple[Reply | str, ConversationState]:
    tz = ZoneInfo(clinic.timezone)
    options = [
        Option(str(i), _fmt_slot(appt.slot_start, tz))
        for i, appt in enumerate(upcoming, start=1)
    ]
    options.append(Option("0", "Back to menu"))
    context = {"mode": mode, "appt_ids": [str(appt.id) for appt in upcoming]}
    return Reply(prompt, options), ConversationState(BOOKING_PICK_APPT, context)


def handle_pick_appt(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    choice = text.strip()
    mode = context.get("mode", "reschedule")
    appt_ids: list[str] = context.get("appt_ids", [])
    if choice == "0":
        return BACK_TO_MENU_TEXT, ConversationState(MAIN_MENU)
    if not choice.isdigit() or not (1 <= int(choice) <= len(appt_ids)):
        return (
            _pick_appt_state(
                session,
                clinic,
                appointments.list_upcoming_for_patient(
                    session, clinic_id=clinic.id, patient_id=patient.id, now=utcnow()
                ),
                mode=mode,
                prompt="Please pick one of these appointments:",
            )
        )
    appointment_id = appt_ids[int(choice) - 1]
    if mode == "cancel":
        return _cancel_confirm_state(session, clinic, appointment_id)
    appt = appointments.get_appointment(
        session, clinic_id=clinic.id, appointment_id=uuid.UUID(appointment_id)
    )
    if appt is None:
        return "That appointment no longer exists.", ConversationState(MAIN_MENU)
    tz = ZoneInfo(clinic.timezone)
    return _pick_day_state(
        session,
        clinic,
        mode="reschedule",
        appointment_id=appointment_id,
        lead=f"Rescheduling your appointment on {_fmt_slot(appt.slot_start, tz)}.",
    )


# --- cancel confirmation ------------------------------------------------------


def _cancel_confirm_state(
    session: Session, clinic: Clinic, appointment_id: str
) -> tuple[Reply | str, ConversationState]:
    appt = appointments.get_appointment(
        session, clinic_id=clinic.id, appointment_id=uuid.UUID(appointment_id)
    )
    if appt is None:
        return "That appointment no longer exists.", ConversationState(MAIN_MENU)
    tz = ZoneInfo(clinic.timezone)
    reply = Reply(
        f"Cancel your appointment on {_fmt_slot(appt.slot_start, tz)}? "
        "Reply yes to confirm.",
        [Option("1", "Yes, cancel"), Option("0", "No, keep it")],
    )
    return reply, ConversationState(
        BOOKING_CANCEL_CONFIRM, {"appointment_id": appointment_id}
    )


def handle_cancel_confirm(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    answer = text.strip().lower()
    appointment_id = context.get("appointment_id")
    if answer in _NO or answer in {"keep"}:
        return (
            "Okay, keeping your appointment. Reply 'help' for the menu.",
            ConversationState(MAIN_MENU),
        )
    if answer not in _YES:
        return (
            Reply(
                "Please reply yes to cancel, or no to keep it.",
                [Option("1", "Yes, cancel"), Option("0", "No, keep it")],
            ),
            ConversationState(BOOKING_CANCEL_CONFIRM, context),
        )

    appointment = appointments.get_appointment(
        session, clinic_id=clinic.id, appointment_id=uuid.UUID(appointment_id)
    )
    if appointment is None:
        return "That appointment no longer exists.", ConversationState(MAIN_MENU)
    tz = ZoneInfo(clinic.timezone)
    when = _fmt_slot(appointment.slot_start, tz)
    appointments.cancel_appointment(session, appointment)
    audit.log_event(
        session,
        clinic_id=clinic.id,
        patient_id=patient.id,
        event_type="appointment_cancelled",
        payload={"appointment_id": str(appointment.id)},
    )
    _on_cancelled(session, clinic, patient, appointment)
    return _offer_new_reply(
        f"Your appointment on {when} has been cancelled.\n\n"
        "Would you like to book a new appointment instead?"
    )


# --- "book a new one instead?" --------------------------------------------------


def _offer_new_reply(body: str) -> tuple[Reply, ConversationState]:
    reply = Reply(
        body, [Option("1", "Yes, book new"), Option("0", "No thanks")]
    )
    return reply, ConversationState(BOOKING_OFFER_NEW, {})


def handle_offer_new(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    answer = text.strip().lower()
    if answer in _YES or answer in {"book", "new"}:
        return _pick_day_state(
            session,
            clinic,
            mode="book",
            appointment_id=None,
            lead="Let's book a new appointment.",
        )
    return BACK_TO_MENU_TEXT, ConversationState(MAIN_MENU)


# --- reminder hooks (Session 7) -----------------------------------------------


def _on_confirmed(session, clinic, patient, appointment: Appointment) -> None:
    """Session 7: (re)schedule the pre-visit reminder. On reschedule the old
    pending reminder is cancelled first, so exactly one is ever pending."""
    reminders.cancel_pending_for_ref(session, clinic_id=clinic.id, ref_id=appointment.id)
    lead = timedelta(hours=settings.appointment_reminder_lead_hours)
    send_at = ensure_utc(appointment.slot_start) - lead
    if send_at <= utcnow():
        return  # slot is closer than the lead time — skip rather than spam
    tz = ZoneInfo(clinic.timezone)
    text = (
        f"Reminder: your appointment at {clinic.name} is on "
        f"{_fmt_slot(appointment.slot_start, tz)}. Reply 1 to manage it."
    )
    reminders.schedule_reminder(
        session,
        clinic_id=clinic.id,
        patient_id=patient.id,
        kind="appointment",
        payload={"text": text, "appointment_id": str(appointment.id)},
        send_at=send_at,
        ref_id=appointment.id,
    )
    audit.log_event(
        session,
        clinic_id=clinic.id,
        patient_id=patient.id,
        event_type="reminder_scheduled",
        payload={
            "kind": "appointment",
            "appointment_id": str(appointment.id),
            "send_at": send_at.isoformat(),
        },
    )


def _on_cancelled(session, clinic, patient, appointment: Appointment) -> None:
    """Session 7: a cancelled appointment must never remind anyone."""
    cancelled = reminders.cancel_pending_for_ref(
        session, clinic_id=clinic.id, ref_id=appointment.id
    )
    if cancelled:
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="reminder_cancelled",
            payload={"appointment_id": str(appointment.id), "count": cancelled},
        )
