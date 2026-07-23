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


def mark_sent(session: Session, checkin: AdherenceCheckin, *, when: datetime) -> None:
    """Stamp when the reply window opened (dose delivery time)."""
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


def get_awaiting_by_dose_reminder(
    session: Session, *, clinic_id: uuid.UUID, dose_reminder_id: uuid.UUID
) -> AdherenceCheckin | None:
    """The still-open check-in for a specific dose reminder — what a tapped
    'Taken'/'Skipped' button on that dose resolves (the button id carries the
    dose reminder id)."""
    return session.execute(
        select(AdherenceCheckin).where(
            AdherenceCheckin.clinic_id == clinic_id,
            AdherenceCheckin.dose_reminder_id == dose_reminder_id,
            AdherenceCheckin.status == "awaiting",
        )
        .order_by(AdherenceCheckin.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def mark_confirmed(
    session: Session, checkin: AdherenceCheckin, *, when: datetime
) -> None:
    checkin.status = "confirmed"
    checkin.confirmed_at = when
    session.flush()


def mark_skipped(
    session: Session, checkin: AdherenceCheckin, *, when: datetime
) -> None:
    """Patient tapped 'Skipped' — an explicit skip, recorded distinctly from
    passive no_response silence."""
    checkin.status = "skipped"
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
    """{'confirmed': n, 'awaiting': n, 'no_response': n, 'skipped': n} for the
    patient view."""
    rows = session.execute(
        select(AdherenceCheckin.status, func.count())
        .where(
            AdherenceCheckin.clinic_id == clinic_id,
            AdherenceCheckin.patient_id == patient_id,
        )
        .group_by(AdherenceCheckin.status)
    ).all()
    summary = {"confirmed": 0, "awaiting": 0, "no_response": 0, "skipped": 0}
    for status, count in rows:
        summary[status] = count
    return summary
