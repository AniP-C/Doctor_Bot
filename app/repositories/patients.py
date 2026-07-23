"""Patient access, always clinic-scoped."""
import uuid
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import Patient


def create_patient(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    phone_e164: str,
    name: str | None = None,
    preferred_language: str | None = None,
    source: str | None = None,
    campaign: str | None = None,
) -> Patient:
    patient = Patient(
        clinic_id=clinic_id,
        phone_e164=phone_e164,
        name=name,
        preferred_language=preferred_language,
        source=source,
        campaign=campaign,
    )
    session.add(patient)
    session.flush()
    return patient


def get_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID
) -> Patient | None:
    return session.execute(
        select(Patient).where(
            Patient.clinic_id == clinic_id, Patient.id == patient_id
        )
    ).scalar_one_or_none()


def get_patient_by_phone(
    session: Session, *, clinic_id: uuid.UUID, phone_e164: str
) -> Patient | None:
    """The returning-patient lookup (Session 2): same phone at another clinic
    is a different Patient row, so clinic_id is part of the key."""
    return session.execute(
        select(Patient).where(
            Patient.clinic_id == clinic_id, Patient.phone_e164 == phone_e164
        )
    ).scalar_one_or_none()


def list_patients(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    q: str | None = None,
    limit: int = 200,
    visited_only: bool = False,
) -> list[Patient]:
    """Dashboard list/search (Session 9): newest first, optional name/phone
    substring filter. visited_only narrows to actual clinic patients — those
    marked visited at least once, or pre-registered by reception (manual) —
    hiding WhatsApp-only contacts (the Patients-tab default)."""
    stmt = select(Patient).where(Patient.clinic_id == clinic_id)
    if visited_only:
        stmt = stmt.where(
            or_(Patient.first_visited_at.is_not(None), Patient.source == "manual")
        )
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(Patient.phone_e164.like(like), Patient.name.ilike(like))
        )
    return list(
        session.execute(
            stmt.order_by(Patient.created_at.desc()).limit(limit)
        ).scalars()
    )


def mark_visited(session: Session, patient: Patient, *, when: datetime) -> None:
    """First 'Mark visited' on any of the patient's appointments promotes
    them from WhatsApp contact to actual patient (Patients-tab membership).
    Only the FIRST visit is recorded; later visits leave it untouched."""
    if patient.first_visited_at is None:
        patient.first_visited_at = when
        session.flush()


def touch_last_inbound(session: Session, patient: Patient, *, when: datetime) -> None:
    """Stamp the patient's most recent inbound message time — called on every
    inbound WhatsApp message (new or returning patient). Drives the dashboard's
    WhatsApp 24h reply-window indicator."""
    patient.last_inbound_at = when
    session.flush()


def count_patients(session: Session, *, clinic_id: uuid.UUID) -> int:
    return session.execute(
        select(func.count()).select_from(Patient).where(Patient.clinic_id == clinic_id)
    ).scalar_one()


class PhoneInUse(Exception):
    """Another patient at this clinic already has the requested phone."""


def update_patient(
    session: Session,
    patient: Patient,
    *,
    name: str | None = None,
    age: int | None = None,
    phone_e164: str | None = None,
) -> Patient:
    """Dashboard edit of basic info (Session 9). Only provided fields change;
    pass an empty string to clear name. Phone changes are guarded against the
    (clinic_id, phone) unique constraint so a clash returns a clean error."""
    if name is not None:
        patient.name = name.strip() or None
    if age is not None:
        patient.age = age
    if phone_e164 is not None and phone_e164 != patient.phone_e164:
        clash = get_patient_by_phone(
            session, clinic_id=patient.clinic_id, phone_e164=phone_e164
        )
        if clash is not None and clash.id != patient.id:
            raise PhoneInUse(phone_e164)
        patient.phone_e164 = phone_e164
    session.flush()
    return patient
