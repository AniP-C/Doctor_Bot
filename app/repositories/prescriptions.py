"""Prescription records (Session 9). Structured manual entry; optional file."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Prescription


def create_prescription(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    text: str,
    entered_by: str,
    attachment_path: str | None = None,
) -> Prescription:
    prescription = Prescription(
        clinic_id=clinic_id,
        patient_id=patient_id,
        text=text,
        entered_by=entered_by,
        attachment_path=attachment_path,
    )
    session.add(prescription)
    session.flush()
    return prescription


def list_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID, limit: int = 50
) -> list[Prescription]:
    return list(
        session.execute(
            select(Prescription)
            .where(
                Prescription.clinic_id == clinic_id,
                Prescription.patient_id == patient_id,
            )
            .order_by(Prescription.created_at.desc())
            .limit(limit)
        ).scalars()
    )
