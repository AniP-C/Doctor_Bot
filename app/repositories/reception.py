"""ReceptionRequest access: write when a patient sends a reception message,
read/resolve from the dashboard's Reception inbox."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ReceptionRequest


def create(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    text: str,
    message_id: str | None = None,
) -> ReceptionRequest:
    request = ReceptionRequest(
        clinic_id=clinic_id,
        patient_id=patient_id,
        text=text,
        message_id=message_id,
        status="open",
    )
    session.add(request)
    session.flush()
    return request


def get(
    session: Session, *, clinic_id: uuid.UUID, request_id: uuid.UUID
) -> ReceptionRequest | None:
    return session.execute(
        select(ReceptionRequest).where(
            ReceptionRequest.clinic_id == clinic_id,
            ReceptionRequest.id == request_id,
        )
    ).scalar_one_or_none()


def list_open(
    session: Session, *, clinic_id: uuid.UUID, limit: int = 100
) -> list[ReceptionRequest]:
    """Newest first — the reception inbox."""
    return list(
        session.execute(
            select(ReceptionRequest)
            .where(
                ReceptionRequest.clinic_id == clinic_id,
                ReceptionRequest.status == "open",
            )
            .order_by(ReceptionRequest.created_at.desc())
            .limit(limit)
        ).scalars()
    )


def mark_handled(session: Session, request: ReceptionRequest) -> ReceptionRequest:
    request.status = "handled"
    session.flush()
    return request
