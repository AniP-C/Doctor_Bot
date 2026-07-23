"""AdherenceCheckin access (Session 9)."""
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AdherenceCheckin


def create_checkin(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    regimen_id: uuid.UUID,
    dose_reminder_id: uuid.UUID,
) -> AdherenceCheckin:
    checkin = AdherenceCheckin(
        clinic_id=clinic_id,
        patient_id=patient_id,
        regimen_id=regimen_id,
        dose_reminder_id=dose_reminder_id,
        status="awaiting",
    )
    session.add(checkin)
    session.flush()
    return checkin


def get_checkin(
    session: Session, *, clinic_id: uuid.UUID, checkin_id: uuid.UUID
) -> AdherenceCheckin | None:
    return session.execute(
        select(AdherenceCheckin).where(
            AdherenceCheckin.clinic_id == clinic_id,
            AdherenceCheckin.id == checkin_id,
        )
    ).scalar_one_or_none()


def set_checkin_reminder(
    session: Session, checkin: AdherenceCheckin, *, reminder_id: uuid.UUID
) -> None:
    checkin.checkin_reminder_id = reminder_id
    session.flush()


def mark_sent(session: Session, checkin: AdherenceCheckin, *, when: datetime) -> None:
    """The check-in message went out — the reply window starts now."""
    if checkin.sent_at is None:
        checkin.sent_at = when
    session.flush()


def latest_awaiting_for_patient(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    now: datetime,
    window_hours: int,
) -> AdherenceCheckin | None:
    """The most recent check-in this patient could still be replying to: sent,
    still awaiting, and within the reply window. This is what a patient's
    "OK" confirms."""
    cutoff = now - timedelta(hours=window_hours)
    return session.execute(
        select(AdherenceCheckin)
        .where(
            AdherenceCheckin.clinic_id == clinic_id,
            AdherenceCheckin.patient_id == patient_id,
            AdherenceCheckin.status == "awaiting",
            AdherenceCheckin.sent_at.is_not(None),
            AdherenceCheckin.sent_at >= cutoff,
        )
        .order_by(AdherenceCheckin.sent_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def mark_confirmed(
    session: Session, checkin: AdherenceCheckin, *, when: datetime
) -> None:
    checkin.status = "confirmed"
    checkin.confirmed_at = when
    session.flush()


def expire_stale(
    session: Session, *, clinic_id: uuid.UUID, now: datetime, window_hours: int
) -> int:
    """Flip sent-but-unanswered check-ins past the window to no_response — we
    LOG the silence (adherence data) but never nag the patient."""
    cutoff = now - timedelta(hours=window_hours)
    stale = list(
        session.execute(
            select(AdherenceCheckin).where(
                AdherenceCheckin.clinic_id == clinic_id,
                AdherenceCheckin.status == "awaiting",
                AdherenceCheckin.sent_at.is_not(None),
                AdherenceCheckin.sent_at < cutoff,
            )
        ).scalars()
    )
    for checkin in stale:
        checkin.status = "no_response"
    session.flush()
    return len(stale)


def summary_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID
) -> dict[str, int]:
    """{'confirmed': n, 'awaiting': n, 'no_response': n} for the patient view."""
    rows = session.execute(
        select(AdherenceCheckin.status, func.count())
        .where(
            AdherenceCheckin.clinic_id == clinic_id,
            AdherenceCheckin.patient_id == patient_id,
        )
        .group_by(AdherenceCheckin.status)
    ).all()
    summary = {"confirmed": 0, "awaiting": 0, "no_response": 0}
    for status, count in rows:
        summary[status] = count
    return summary
