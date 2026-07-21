"""MedicineRegimen access (Session 8)."""
import uuid
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MedicineRegimen


def create_regimen(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    medicine_name: str,
    dose: str,
    times: list[str],
    start_date: date,
    end_date: date | None,
    note: str | None,
    entered_by: str,
) -> MedicineRegimen:
    regimen = MedicineRegimen(
        clinic_id=clinic_id,
        patient_id=patient_id,
        medicine_name=medicine_name,
        dose=dose,
        times=times,
        start_date=start_date,
        end_date=end_date,
        note=note,
        entered_by=entered_by,
    )
    session.add(regimen)
    session.flush()
    return regimen


def get_regimen(
    session: Session, *, clinic_id: uuid.UUID, regimen_id: uuid.UUID
) -> MedicineRegimen | None:
    return session.execute(
        select(MedicineRegimen).where(
            MedicineRegimen.clinic_id == clinic_id,
            MedicineRegimen.id == regimen_id,
        )
    ).scalar_one_or_none()


def end_regimen(
    session: Session, regimen: MedicineRegimen, *, end_date: date
) -> MedicineRegimen:
    regimen.end_date = end_date
    session.flush()
    return regimen


def list_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID
) -> list[MedicineRegimen]:
    """Patient detail view (Session 9), newest first."""
    return list(
        session.execute(
            select(MedicineRegimen)
            .where(
                MedicineRegimen.clinic_id == clinic_id,
                MedicineRegimen.patient_id == patient_id,
            )
            .order_by(MedicineRegimen.created_at.desc())
        ).scalars()
    )
