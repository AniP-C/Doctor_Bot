"""Follow-up records (Session 9). Optional date + note; clinic-side only."""
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FollowUp


def create_follow_up(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    entered_by: str,
    due_date: date | None = None,
    note: str | None = None,
) -> FollowUp:
    follow_up = FollowUp(
        clinic_id=clinic_id,
        patient_id=patient_id,
        entered_by=entered_by,
        due_date=due_date,
        note=note,
    )
    session.add(follow_up)
    session.flush()
    return follow_up


def list_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID, limit: int = 50
) -> list[FollowUp]:
    return list(
        session.execute(
            select(FollowUp)
            .where(
                FollowUp.clinic_id == clinic_id,
                FollowUp.patient_id == patient_id,
            )
            # Open ones first, then by due date / recency.
            .order_by(FollowUp.status, FollowUp.due_date, FollowUp.created_at.desc())
            .limit(limit)
        ).scalars()
    )
