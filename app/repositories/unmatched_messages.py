"""The unmatched-text review queue (Session 5): write on classification
miss, read when tuning the keyword rules / building the v2 eval set.
"""
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import UnmatchedMessage


def log_unmatched(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    text: str,
    message_id: str | None = None,
) -> UnmatchedMessage:
    entry = UnmatchedMessage(
        clinic_id=clinic_id,
        patient_id=patient_id,
        text=text,
        message_id=message_id,
    )
    session.add(entry)
    session.flush()
    return entry


def list_unmatched(
    session: Session, *, clinic_id: uuid.UUID, limit: int = 100
) -> list[UnmatchedMessage]:
    """Newest first — the review queue."""
    return list(
        session.execute(
            select(UnmatchedMessage)
            .where(UnmatchedMessage.clinic_id == clinic_id)
            .order_by(UnmatchedMessage.created_at.desc())
            .limit(limit)
        ).scalars()
    )


def count_since(session: Session, *, clinic_id: uuid.UUID, since: datetime) -> int:
    """Dashboard overview card (Session 9)."""
    return session.execute(
        select(func.count())
        .select_from(UnmatchedMessage)
        .where(
            UnmatchedMessage.clinic_id == clinic_id,
            UnmatchedMessage.created_at >= since,
        )
    ).scalar_one()
