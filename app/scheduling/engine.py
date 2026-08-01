"""The reminder worker (Session 7).

ADR (also in docs/architecture.md): **APScheduler in-process**, not
Celery+Redis. Why: the POC runs a single uvicorn worker on a machine with
no Redis/Docker; APScheduler is zero-infra and this function is a plain
callable, so the Celery upgrade (needed once there are multiple workers /
many clinics) reuses `send_due_reminders` as the task body unchanged.

Design points:
- RLS-respecting: iterates clinics from the (non-RLS) registry, then does
  each clinic's work inside its own tenant_session — the worker never
  needs a BYPASSRLS role.
- Idempotent-by-status: a reminder is processed only while `pending`;
  status flips are committed per reminder, so a second run (or an overlap,
  prevented anyway via max_instances=1) never re-sends. `failed` is
  terminal in v1 — no automatic retries (operator re-schedules).
- Consent-gated: every send re-checks active `service` consent at send
  time (defensive; STOP in Session 15 relies on this).
"""
import logging

from app.channels.base import ChannelSendError, MessagingChannel, OutboundMessage
from app.channels.factory import get_channel_for_clinic
from app.config import settings
from app.db import get_session_factory, tenant_session
from app.repositories import adherence, audit, clinics, consents, patients, reminders, review_requests
from app.scheduling import adherence as adherence_flow
from app.scheduling import reviews as reviews_flow
from app.timeutil import reply_window_open, utcnow

logger = logging.getLogger(__name__)


def send_due_reminders(*, session_factory=None, channel: MessagingChannel | None = None, now=None) -> int:
    """Send everything due. Returns how many were actually sent.

    `channel`, when passed, is used for every clinic (tests inject a fake here).
    When omitted, each clinic's reminders go out through ITS OWN channel — its
    per-clinic WhatsApp number if configured, else the shared default.
    """
    factory = session_factory or get_session_factory()
    override_channel = channel  # explicit caller/test channel, or None
    now = now or utcnow()

    with factory() as session:
        # active_only: a deactivated ("removed") clinic never sends reminders.
        # Load full clinic rows (not just ids) so we can resolve per-clinic creds.
        clinic_list = [
            (clinic.id, clinic)
            for clinic in clinics.list_clinics(session, active_only=True)
        ]

    total_sent = 0
    for clinic_id, clinic in clinic_list:
        clinic_channel = get_channel_for_clinic(clinic, fallback=override_channel)
        with tenant_session(clinic_id, session_factory=factory) as session:
            # Log-and-forget: mark check-ins nobody answered in time (Session 9).
            adherence.expire_stale(
                session,
                clinic_id=clinic_id,
                now=now,
                window_hours=settings.adherence_response_window_hours,
            )
            for reminder in reminders.due_pending(session, clinic_id=clinic_id, now=now):
                total_sent += _process_one(session, clinic_channel, clinic_id, reminder, now)
                session.commit()  # per-reminder: a crash never re-sends the batch
    return total_sent


def _process_one(session, channel: MessagingChannel, clinic_id, reminder, now) -> int:
    patient = patients.get_patient(
        session, clinic_id=clinic_id, patient_id=reminder.patient_id
    )
    if patient is None or not consents.has_active_consent(
        session,
        clinic_id=clinic_id,
        patient_id=reminder.patient_id,
        consent_type="service",
    ):
        # Never message without active consent — mark, log, move on.
        reminder.status = "cancelled"
        reminder.payload = {**(reminder.payload or {}), "skipped_reason": "no_active_consent"}
        audit.log_event(
            session,
            clinic_id=clinic_id,
            patient_id=reminder.patient_id,
            event_type="reminder_skipped_no_consent",
            payload={"reminder_id": str(reminder.id), "kind": reminder.kind},
        )
        return 0

    if reminder.kind == "review_request":
        # A review ask isn't worth a paid template — per product decision, if
        # the window is closed at the 3h mark we do NOT send at all; the ask
        # waits for a manual dashboard trigger once the patient messages
        # again (app.internal_api review-requests endpoints).
        if not reply_window_open(patient.last_inbound_at, now=now):
            reminder.status = "cancelled"
            reminder.payload = {
                **(reminder.payload or {}), "skipped_reason": "window_closed_awaiting_staff"
            }
            review = _review_for_reminder(session, clinic_id, reminder)
            if review is not None:
                review_requests.mark_awaiting_staff(session, review)
            audit.log_event(
                session,
                clinic_id=clinic_id,
                patient_id=reminder.patient_id,
                event_type="review_request_awaiting_staff",
                payload={"reminder_id": str(reminder.id)},
            )
            return 0
        options = reviews_flow.step1_options()
        text = reviews_flow.STEP1_TEXT
    else:
        # Medicine doses carry one-tap ✅ Taken / Skipped buttons (adherence);
        # other kinds are plain text. Adapters fall back to numbered text where
        # native buttons aren't available.
        options = (
            adherence_flow.dose_response_options(reminder.id)
            if reminder.kind == "medicine"
            else []
        )
        text = reminder.payload["text"]

    try:
        channel.send(OutboundMessage(to=patient.phone_e164, text=text, options=options))
    except Exception as exc:
        # Record a diagnosable reason. The common production case is the 24h
        # window (needs_template) — surfaced so an operator can tell a policy
        # refusal from a real outage.
        needs_template = isinstance(exc, ChannelSendError) and exc.needs_template
        reason = (
            "outside_24h_window_needs_template" if needs_template else str(exc)[:200]
        )
        logger.warning("Reminder %s send failed: %s", reminder.id, reason)
        reminder.status = "failed"
        reminder.payload = {**(reminder.payload or {}), "failed_reason": reason}
        audit.log_event(
            session,
            clinic_id=clinic_id,
            patient_id=reminder.patient_id,
            event_type="reminder_failed",
            payload={
                "reminder_id": str(reminder.id),
                "kind": reminder.kind,
                "reason": reason,
            },
        )
        return 0

    reminder.status = "sent"
    reminder.sent_at = now
    audit.log_event(
        session,
        clinic_id=clinic_id,
        patient_id=reminder.patient_id,
        event_type="reminder_sent",
        payload={
            "reminder_id": str(reminder.id),
            "kind": reminder.kind,
            "ref_id": str(reminder.ref_id) if reminder.ref_id else None,
        },
    )
    _after_send(session, clinic_id, reminder, now)
    return 1


def _review_for_reminder(session, clinic_id, reminder):
    """The ReviewRequest tracking this reminder's own two-step lifecycle
    (the ScheduledReminder row only tracks the ask itself)."""
    if reminder.ref_id is None:
        return None
    return review_requests.get_by_appointment(
        session, clinic_id=clinic_id, appointment_id=reminder.ref_id
    )


def _after_send(session, clinic_id, reminder, now) -> None:
    """Post-send hooks, best-effort — never fail a completed send.
    - A delivered medicine dose opens its adherence check-in (the ✅ Taken /
      Skipped buttons ride on the dose itself, so the reply window starts now).
    - A delivered review-request step-1 ask marks its ReviewRequest so the
      next tap (good/mid/bad) has something to resolve."""
    try:
        if reminder.kind == "medicine":
            adherence_flow.on_medicine_reminder_sent(
                session, clinic_id=clinic_id, dose_reminder=reminder
            )
        elif reminder.kind == "review_request":
            review = _review_for_reminder(session, clinic_id, reminder)
            if review is not None:
                review_requests.mark_step1_sent(session, review, when=now)
    except Exception:
        logger.exception("Adherence hook failed for reminder %s", reminder.id)
