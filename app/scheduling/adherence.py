"""Medicine adherence tracking (Session 9; one-tap buttons pass 2026-07-23).

Each medicine dose reminder now carries tappable buttons — **✅ Taken** and
**Skipped** — right on the dose message (see dose_response_options / the reminder
engine). When the dose is delivered we open ONE AdherenceCheckin row for it
(status awaiting) and stamp sent_at = delivery time; the patient's tap (or a
typed "ok") resolves it to confirmed/skipped, and silence past the window is
logged no_response — never chased.

WHY THIS EARNS ITS KEEP — do not "simplify" the tracking away:
  1. Adherence signal: the clinic sees whether patients actually take their
     medicines, per dose, over time.
  2. WhatsApp cost mechanism: a patient reply/tap REOPENS the 24-hour free
     service window (master plan §2 / §8 — Twilio/Meta only bill freely
     inside that window; business-initiated messages outside it need paid
     templates). A one-tap "Taken" keeps the conversation window warm, so the
     NEXT clinic message (next dose reminder, report-ready ping, booking
     nudge) lands free instead of as a paid template.

Design note: the buttons ride on the dose reminder itself, so there is NO
separate "did you take it?" follow-up message anymore (that earlier design is
retired). The dose button id encodes the dose reminder id, so a tap is linked to
the exact dose; a typed "ok" falls back to the newest awaiting check-in in the
reply window.
"""
import logging
import uuid

from sqlalchemy.orm import Session

from app.channels.base import Option
from app.config import settings
from app.models import ScheduledReminder
from app.repositories import adherence
from app.timeutil import utcnow

logger = logging.getLogger(__name__)

# Dose-button id prefixes: the id carries the dose reminder id so a tap links
# to the exact dose. Shared with the reminder engine (builds them) and the
# router (parses them).
MED_TAKEN_PREFIX = "medtaken:"
MED_SKIP_PREFIX = "medskip:"

TAKEN_ACK = "Great — logged as taken. 🙏 Take care."
SKIPPED_ACK = "Noted — logged as skipped. Take care."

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


def dose_response_options(dose_reminder_id: uuid.UUID) -> list[Option]:
    """The ✅ Taken / Skipped buttons attached to a medicine dose reminder. The
    ids carry the dose reminder id so a tap resolves the exact dose."""
    return [
        Option(f"{MED_TAKEN_PREFIX}{dose_reminder_id}", "✅ Taken"),
        Option(f"{MED_SKIP_PREFIX}{dose_reminder_id}", "Skipped"),
    ]


def on_medicine_reminder_sent(
    session: Session, *, clinic_id: uuid.UUID, dose_reminder: ScheduledReminder
) -> None:
    """Called right after a medicine dose reminder is delivered: open the
    adherence row for it and stamp sent_at = now (the buttons ride on the dose
    itself, so the reply window starts at delivery — there's no separate
    check-in message). Best-effort — a failure here must never fail the dose
    send that already happened."""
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
    adherence.mark_sent(session, checkin, when=utcnow())


def try_record_dose_tap(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    interactive_id: str | None,
) -> str | None:
    """If `interactive_id` is a medicine dose button tap, record the outcome
    against that dose and return a short ack; otherwise None. Returns an ack
    even when the check-in is already resolved/expired, so a late tap gets a
    friendly reply instead of falling through to 'unmatched'."""
    if not interactive_id:
        return None
    if interactive_id.startswith(MED_TAKEN_PREFIX):
        raw, taken, ack = interactive_id[len(MED_TAKEN_PREFIX):], True, TAKEN_ACK
    elif interactive_id.startswith(MED_SKIP_PREFIX):
        raw, taken, ack = interactive_id[len(MED_SKIP_PREFIX):], False, SKIPPED_ACK
    else:
        return None
    try:
        dose_id = uuid.UUID(raw)
    except (ValueError, TypeError):
        return None
    checkin = adherence.get_awaiting_by_dose_reminder(
        session, clinic_id=clinic_id, dose_reminder_id=dose_id
    )
    if checkin is not None and checkin.patient_id == patient_id:
        now = utcnow()
        if taken:
            adherence.mark_confirmed(session, checkin, when=now)
        else:
            adherence.mark_skipped(session, checkin, when=now)
        logger.info(
            "Dose %s marked %s (patient %s)",
            dose_id, "taken" if taken else "skipped", patient_id,
        )
    return ack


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
