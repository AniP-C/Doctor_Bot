"""Appointment access (Session 6). Status transitions happen here so the
handlers stay declarative; callers audit-log every transition.
"""
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Appointment, Patient
from app.models.appointment import ACTIVE_STATUSES
from app.timeutil import ensure_utc


def create_appointment(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    slot_start: datetime,
    slot_end: datetime,
) -> Appointment:
    appointment = Appointment(
        clinic_id=clinic_id,
        patient_id=patient_id,
        slot_start=slot_start,
        slot_end=slot_end,
        status="booked",
    )
    session.add(appointment)
    session.flush()
    return appointment


def get_appointment(
    session: Session, *, clinic_id: uuid.UUID, appointment_id: uuid.UUID
) -> Appointment | None:
    return session.execute(
        select(Appointment).where(
            Appointment.clinic_id == clinic_id, Appointment.id == appointment_id
        )
    ).scalar_one_or_none()


def get_upcoming_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID, now: datetime
) -> Appointment | None:
    """The patient's next active appointment, if any (one active at a time
    is the POC model — booking flow offers manage/reschedule when it exists)."""
    return session.execute(
        select(Appointment)
        .where(
            Appointment.clinic_id == clinic_id,
            Appointment.patient_id == patient_id,
            Appointment.status.in_(ACTIVE_STATUSES),
            Appointment.slot_start >= now,
        )
        .order_by(Appointment.slot_start)
        .limit(1)
    ).scalar_one_or_none()


def list_upcoming_for_patient(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    now: datetime,
    limit: int = 8,
) -> list[Appointment]:
    """Every active upcoming appointment for the patient, soonest first — the
    reschedule/cancel flows list these so the patient can pick which one."""
    return list(
        session.execute(
            select(Appointment)
            .where(
                Appointment.clinic_id == clinic_id,
                Appointment.patient_id == patient_id,
                Appointment.status.in_(ACTIVE_STATUSES),
                Appointment.slot_start >= now,
            )
            .order_by(Appointment.slot_start)
            .limit(limit)
        ).scalars()
    )


def booked_slot_starts(
    session: Session, *, clinic_id: uuid.UUID, start: datetime, end: datetime
) -> set[datetime]:
    """UTC starts of every active appointment in [start, end) — the
    exclusion set for slot generation."""
    rows = session.execute(
        select(Appointment.slot_start).where(
            Appointment.clinic_id == clinic_id,
            Appointment.status.in_(ACTIVE_STATUSES),
            Appointment.slot_start >= start,
            Appointment.slot_start < end,
        )
    ).scalars()
    return {ensure_utc(dt) for dt in rows}


def reschedule_appointment(
    session: Session,
    appointment: Appointment,
    *,
    slot_start: datetime,
    slot_end: datetime,
) -> Appointment:
    appointment.slot_start = slot_start
    appointment.slot_end = slot_end
    appointment.status = "rescheduled"
    session.flush()
    return appointment


def cancel_appointment(session: Session, appointment: Appointment) -> Appointment:
    appointment.status = "cancelled"
    session.flush()
    return appointment


def complete_appointment(session: Session, appointment: Appointment) -> Appointment:
    """Session 11 uses this to kick off the review flow."""
    appointment.status = "completed"
    session.flush()
    return appointment


# --- Dashboard reads (Session 9) ---------------------------------------------


def list_upcoming_with_patients(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    now: datetime,
    days: int = 7,
    limit: int = 200,
) -> list[tuple[Appointment, Patient]]:
    """Active appointments in [now, now+days) with their patients, soonest
    first — the staff schedule view."""
    rows = session.execute(
        select(Appointment, Patient)
        .join(Patient, Appointment.patient_id == Patient.id)
        .where(
            Appointment.clinic_id == clinic_id,
            Appointment.status.in_(ACTIVE_STATUSES),
            Appointment.slot_start >= now,
            Appointment.slot_start < now + timedelta(days=days),
        )
        .order_by(Appointment.slot_start)
        .limit(limit)
    ).all()
    return [(appointment, patient) for appointment, patient in rows]


def count_upcoming(
    session: Session, *, clinic_id: uuid.UUID, now: datetime, days: int = 7
) -> int:
    return session.execute(
        select(func.count())
        .select_from(Appointment)
        .where(
            Appointment.clinic_id == clinic_id,
            Appointment.status.in_(ACTIVE_STATUSES),
            Appointment.slot_start >= now,
            Appointment.slot_start < now + timedelta(days=days),
        )
    ).scalar_one()


def list_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID, limit: int = 20
) -> list[Appointment]:
    """Patient history, newest first (any status — cancellations included)."""
    return list(
        session.execute(
            select(Appointment)
            .where(
                Appointment.clinic_id == clinic_id,
                Appointment.patient_id == patient_id,
            )
            .order_by(Appointment.slot_start.desc())
            .limit(limit)
        ).scalars()
    )
