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

from app.channels.base import MessagingChannel, OutboundMessage
from app.channels.factory import get_channel
from app.config import settings
from app.db import get_session_factory, tenant_session
from app.repositories import adherence, audit, clinics, consents, patients, reminders
from app.scheduling import adherence as adherence_flow
from app.timeutil import utcnow

logger = logging.getLogger(__name__)


def send_due_reminders(*, session_factory=None, channel: MessagingChannel | None = None, now=None) -> int:
    """Send everything due. Returns how many were actually sent."""
    factory = session_factory or get_session_factory()
    channel = channel or get_channel()
    now = now or utcnow()

    with factory() as session:
        clinic_ids = [clinic.id for clinic in clinics.list_clinics(session)]

    total_sent = 0
    for clinic_id in clinic_ids:
        with tenant_session(clinic_id, session_factory=factory) as session:
            # Log-and-forget: mark check-ins nobody answered in time (Session 9).
            adherence.expire_stale(
                session,
                clinic_id=clinic_id,
                now=now,
                window_hours=settings.adherence_response_window_hours,
            )
            for reminder in reminders.due_pending(session, clinic_id=clinic_id, now=now):
                total_sent += _process_one(session, channel, clinic_id, reminder, now)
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

    try:
        channel.send(OutboundMessage(to=patient.phone_e164, text=reminder.payload["text"]))
    except Exception:
        logger.exception("Reminder %s send failed", reminder.id)
        reminder.status = "failed"
        audit.log_event(
            session,
            clinic_id=clinic_id,
            patient_id=reminder.patient_id,
            event_type="reminder_failed",
            payload={"reminder_id": str(reminder.id), "kind": reminder.kind},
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
    _after_send(session, clinic_id, reminder)
    return 1


def _after_send(session, clinic_id, reminder) -> None:
    """Adherence hooks (Session 9), best-effort — never fail a completed send.
    A medicine dose schedules its check-in; a delivered check-in stamps its
    send time (the reply window)."""
    try:
        if reminder.kind == "medicine":
            adherence_flow.on_medicine_reminder_sent(
                session, clinic_id=clinic_id, dose_reminder=reminder
            )
        elif reminder.kind == "follow_up" and (reminder.payload or {}).get(
            "adherence_checkin_id"
        ):
            adherence_flow.on_checkin_reminder_sent(
                session, clinic_id=clinic_id, checkin_reminder=reminder
            )
    except Exception:
        logger.exception("Adherence hook failed for reminder %s", reminder.id)
