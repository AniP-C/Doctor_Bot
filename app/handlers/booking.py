"""Menu item 1: appointment booking & reschedule (Session 6).

Multi-step, state-machine-driven. States owned by this module:

  booking_pick_slot   patient sees numbered free slots; picks one (0 = back)
                      context: {mode: book|reschedule, slots: [iso…],
                                appointment_id?: str}
  booking_confirm     yes/no on the chosen slot
                      context: pick_slot's + {chosen: iso}
  booking_manage      patient already has an upcoming appointment:
                      1 reschedule / 2 cancel / anything else keeps it
                      context: {appointment_id: str}

Availability is re-checked at confirmation (the slot may have been taken
while the patient was deciding) — losing that race re-shows fresh slots.
Every booked/rescheduled/cancelled transition is audit-logged.

Times display in the clinic's timezone; storage is UTC (app/timeutil.py).
"""
import uuid
from datetime import datetime, timedelta, timezone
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

BOOKING_PICK_SLOT = "booking_pick_slot"
BOOKING_CONFIRM = "booking_confirm"
BOOKING_MANAGE = "booking_manage"

MAIN_MENU = "main_menu"  # kept in sync with router.py

SLOT_WINDOW_DAYS = 7
SLOTS_SHOWN = 6

NO_SLOTS_TEXT = (
    "Sorry, there are no free slots in the next 7 days. "
    "Reception can help — reply 6 to reach them."
)
BOOKING_UNAVAILABLE_TEXT = (
    "Online booking isn't set up yet — please ask reception (option 6)."
)
BACK_TO_MENU_TEXT = "Okay — reply 'help' anytime to see the menu."
SLOT_TAKEN_TEXT = "Oops — that slot was just taken. Here are the latest available:"


def _fmt_slot(dt_utc, tz: ZoneInfo) -> str:
    local = ensure_utc(dt_utc).astimezone(tz)
    hour12 = local.hour % 12 or 12
    suffix = "am" if local.hour < 12 else "pm"
    return f"{local.strftime('%a %d %b')}, {hour12}:{local.minute:02d} {suffix}"


def _slot_list_reply(header: str, slot_isos: list[str], tz: ZoneInfo) -> Reply:
    """Tappable slot list; ids are positional digits ("0" = back), so typed
    numbers behave identically (slot titles stay ≤ 24 chars for WhatsApp)."""
    options = [
        Option(str(i), _fmt_slot(datetime.fromisoformat(iso), tz))
        for i, iso in enumerate(slot_isos, start=1)
    ]
    options.append(Option("0", "Back to menu"))
    return Reply(header, options)


def _confirm_reply(question: str) -> Reply:
    return Reply(question, [Option("1", "Yes"), Option("2", "No, pick another")])


def _pick_slot_state(
    session: Session, clinic: Clinic, *, mode: str, appointment_id: str | None, header: str
) -> tuple[Reply | str, ConversationState]:
    now = utcnow()
    profile = clinic_profiles.get_profile(session, clinic_id=clinic.id)
    if profile is None or not profile.timings:
        return BOOKING_UNAVAILABLE_TEXT, ConversationState(MAIN_MENU)
    horizon = now + timedelta(days=SLOT_WINDOW_DAYS)
    taken = appointments.booked_slot_starts(
        session, clinic_id=clinic.id, start=now, end=horizon
    )
    slots = generate_slots(
        profile.timings,
        clinic.timezone,
        start_from=now,
        days=SLOT_WINDOW_DAYS,
        limit=SLOTS_SHOWN,
        exclude=taken,
    )
    if not slots:
        return NO_SLOTS_TEXT, ConversationState(MAIN_MENU)
    slot_isos = [dt.isoformat() for dt in slots]
    context = {"mode": mode, "slots": slot_isos, "appointment_id": appointment_id}
    reply = _slot_list_reply(header, slot_isos, ZoneInfo(clinic.timezone))
    return reply, ConversationState(BOOKING_PICK_SLOT, context)


def start(
    session: Session, clinic: Clinic, patient: Patient
) -> tuple[Reply | str, ConversationState]:
    """Menu item 1: manage the existing appointment if there is one,
    otherwise offer slots."""
    existing = appointments.get_upcoming_for_patient(
        session, clinic_id=clinic.id, patient_id=patient.id, now=utcnow()
    )
    if existing is not None:
        tz = ZoneInfo(clinic.timezone)
        reply = Reply(
            f"You already have an appointment on "
            f"{_fmt_slot(existing.slot_start, tz)}.",
            [
                Option("1", "Reschedule"),
                Option("2", "Cancel it"),
                Option("3", "Keep it"),
            ],
        )
        return reply, ConversationState(
            BOOKING_MANAGE, {"appointment_id": str(existing.id)}
        )
    return _pick_slot_state(
        session, clinic, mode="book", appointment_id=None, header="Available slots:"
    )


def handle_pick_slot(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    choice = text.strip()
    if choice == "0":
        return BACK_TO_MENU_TEXT, ConversationState(MAIN_MENU)
    slot_isos: list[str] = context.get("slots", [])
    if not choice.isdigit() or not (1 <= int(choice) <= len(slot_isos)):
        tz = ZoneInfo(clinic.timezone)
        return (
            _slot_list_reply("Please pick one of these slots:", slot_isos, tz),
            ConversationState(BOOKING_PICK_SLOT, context),
        )
    chosen = slot_isos[int(choice) - 1]
    tz = ZoneInfo(clinic.timezone)
    verb = "Book" if context.get("mode") == "book" else "Move your appointment to"
    reply = _confirm_reply(f"{verb} {_fmt_slot(datetime.fromisoformat(chosen), tz)}?")
    return reply, ConversationState(BOOKING_CONFIRM, {**context, "chosen": chosen})


def handle_confirm(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    answer = text.strip().lower()
    if answer in {"2", "no", "n", "nahi"}:
        return _pick_slot_state(
            session,
            clinic,
            mode=context.get("mode", "book"),
            appointment_id=context.get("appointment_id"),
            header="No problem — pick another slot:",
        )
    if answer not in {"1", "yes", "y", "haan", "ha"}:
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
        reply, state = _pick_slot_state(
            session,
            clinic,
            mode=context.get("mode", "book"),
            appointment_id=context.get("appointment_id"),
            header=SLOT_TAKEN_TEXT,
        )
        return reply, state

    tz = ZoneInfo(clinic.timezone)
    slot_end = chosen + timedelta(minutes=SLOT_MINUTES)

    if context.get("mode") == "reschedule" and context.get("appointment_id"):
        appointment = appointments.get_appointment(
            session,
            clinic_id=clinic.id,
            appointment_id=uuid.UUID(context["appointment_id"]),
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
        else:
            appointments.reschedule_appointment(
                session, appointment, slot_start=chosen, slot_end=slot_end
            )
            event = "appointment_rescheduled"
        confirmation = f"Rescheduled! Your new time: {_fmt_slot(chosen, tz)}."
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


def handle_manage(
    session: Session, clinic: Clinic, patient: Patient, text: str, context: dict
) -> tuple[Reply | str, ConversationState]:
    choice = text.strip()
    appointment_id = context.get("appointment_id")
    if choice == "1":
        return _pick_slot_state(
            session,
            clinic,
            mode="reschedule",
            appointment_id=appointment_id,
            header="Pick a new slot:",
        )
    if choice == "2":
        appointment = appointments.get_appointment(
            session, clinic_id=clinic.id, appointment_id=uuid.UUID(appointment_id)
        )
        if appointment is None:
            return "That appointment no longer exists.", ConversationState(MAIN_MENU)
        appointments.cancel_appointment(session, appointment)
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="appointment_cancelled",
            payload={"appointment_id": str(appointment.id)},
        )
        _on_cancelled(session, clinic, patient, appointment)
        tz = ZoneInfo(clinic.timezone)
        return (
            f"Your appointment on {_fmt_slot(appointment.slot_start, tz)} "
            "has been cancelled.",
            ConversationState(MAIN_MENU),
        )
    return (
        "Okay, keeping your appointment. Reply 'help' for the menu.",
        ConversationState(MAIN_MENU),
    )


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
        f"{_fmt_slot(appointment.slot_start, tz)}. Reply 1 to reschedule."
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
