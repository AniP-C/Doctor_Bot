"""Medicine adherence check-ins (Session 9).

After a medicine dose reminder is delivered, we schedule ONE short, low-key
follow-up ~45 min later: "Did you take your medicine? Reply OK to confirm."
The patient's reply is logged against that specific dose (adherence data);
silence is logged too (no_response) and never chased.

WHY THIS EARNS ITS KEEP TWICE — do not "simplify" the check-in away:
  1. Adherence signal: the clinic sees whether patients actually take their
     medicines, per dose, over time.
  2. WhatsApp cost mechanism: a patient reply REOPENS the 24-hour free
     service window (master plan §2 / §8 — Twilio/Meta only bill freely
     inside that window; business-initiated messages outside it need paid
     templates). A one-tap "OK" keeps the conversation window warm, so the
     NEXT clinic message (next dose reminder, report-ready ping, booking
     nudge) lands free instead of as a paid template. The nudge that costs
     ~nothing to send buys cheaper sends later.

Mechanics ride entirely on the existing Session-7 reminder engine: the
check-in is just another ScheduledReminder (kind=follow_up) carrying an
adherence_checkin_id in its payload, so cancellation-on-regimen-end and
consent gating already apply for free.
"""
import logging
import uuid
from datetime import timedelta

from sqlalchemy.orm import Session

from app.config import settings
from app.models import ScheduledReminder
from app.repositories import adherence, reminders
from app.timeutil import utcnow

logger = logging.getLogger(__name__)

CHECKIN_TEXT = "Did you take your medicine? Reply OK to confirm. 🙂"

# Confirmation words across EN / Hindi / Hinglish. Kept deliberately small and
# high-precision so we only ever hijack a message that is clearly a reply to
# the check-in (see router integration).
_CONFIRM_WORDS = {
    "ok", "okay", "k", "yes", "y", "yep", "yeah", "done", "taken", "take",
    "haan", "haa", "ha", "haanji", "ji", "liya", "lelia", "leliya", "le liya",
    "kha liya", "khaliya", "confirm", "confirmed", "👍", "✅",
}


def is_confirmation(text: str) -> bool:
    """True if a free-text reply reads as a check-in confirmation."""
    normalized = (text or "").strip().lower().rstrip("!. ")
    return normalized in _CONFIRM_WORDS


def on_medicine_reminder_sent(
    session: Session, *, clinic_id: uuid.UUID, dose_reminder: ScheduledReminder
) -> None:
    """Called right after a medicine dose reminder is delivered: open an
    adherence row and schedule its check-in message. Best-effort — a failure
    here must never fail the dose send that already happened."""
    if not settings.adherence_checkins_enabled:
        return
    regimen_id_raw = (dose_reminder.payload or {}).get("regimen_id")
    if not regimen_id_raw:
        return
    try:
        regimen_id = uuid.UUID(regimen_id_raw)
    except (ValueError, TypeError):
        return

    checkin = adherence.create_checkin(
        session,
        clinic_id=clinic_id,
        patient_id=dose_reminder.patient_id,
        regimen_id=regimen_id,
        dose_reminder_id=dose_reminder.id,
    )
    send_at = utcnow() + timedelta(minutes=settings.adherence_checkin_delay_minutes)
    reminder = reminders.schedule_reminder(
        session,
        clinic_id=clinic_id,
        patient_id=dose_reminder.patient_id,
        kind="follow_up",
        payload={"text": CHECKIN_TEXT, "adherence_checkin_id": str(checkin.id)},
        send_at=send_at,
        # ref_id = regimen so ending the regimen cancels pending check-ins too.
        ref_id=regimen_id,
    )
    adherence.set_checkin_reminder(session, checkin, reminder_id=reminder.id)


def on_checkin_reminder_sent(
    session: Session, *, clinic_id: uuid.UUID, checkin_reminder: ScheduledReminder
) -> None:
    """Called after a check-in message is delivered: stamp sent_at so the
    reply window starts from actual delivery."""
    checkin_id_raw = (checkin_reminder.payload or {}).get("adherence_checkin_id")
    if not checkin_id_raw:
        return
    checkin = adherence.get_checkin(
        session, clinic_id=clinic_id, checkin_id=uuid.UUID(checkin_id_raw)
    )
    if checkin is not None:
        adherence.mark_sent(session, checkin, when=utcnow())


def try_confirm_from_reply(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID, text: str
) -> bool:
    """If this inbound reply confirms a pending check-in, log it. Returns True
    when a check-in was confirmed (the caller then sends a short thanks and
    skips normal menu routing)."""
    if not is_confirmation(text):
        return False
    now = utcnow()
    checkin = adherence.latest_awaiting_for_patient(
        session,
        clinic_id=clinic_id,
        patient_id=patient_id,
        now=now,
        window_hours=settings.adherence_response_window_hours,
    )
    if checkin is None:
        return False
    adherence.mark_confirmed(session, checkin, when=now)
    logger.info("Adherence confirmed: checkin %s patient %s", checkin.id, patient_id)
    return True
