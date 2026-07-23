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
    session: Session, *, clinic_id: uuid.UUID, limit: int = 100, status: str | None = "open"
) -> list[UnmatchedMessage]:
    """Newest first — the review queue. Defaults to only 'open' (still needs
    attention) entries; pass status=None for the full history."""
    stmt = select(UnmatchedMessage).where(UnmatchedMessage.clinic_id == clinic_id)
    if status is not None:
        stmt = stmt.where(UnmatchedMessage.status == status)
    return list(
        session.execute(
            stmt.order_by(UnmatchedMessage.created_at.desc()).limit(limit)
        ).scalars()
    )


def get(
    session: Session, *, clinic_id: uuid.UUID, entry_id: uuid.UUID
) -> UnmatchedMessage | None:
    return session.execute(
        select(UnmatchedMessage).where(
            UnmatchedMessage.clinic_id == clinic_id, UnmatchedMessage.id == entry_id
        )
    ).scalar_one_or_none()


def mark_handled(session: Session, entry: UnmatchedMessage) -> UnmatchedMessage:
    entry.status = "handled"
    session.flush()
    return entry


def count_since(session: Session, *, clinic_id: uuid.UUID, since: datetime) -> int:
    """Dashboard overview card (Session 9): total volume in the window,
    regardless of status — an activity metric, not an inbox count."""
    return session.execute(
        select(func.count())
        .select_from(UnmatchedMessage)
        .where(
            UnmatchedMessage.clinic_id == clinic_id,
            UnmatchedMessage.created_at >= since,
        )
    ).scalar_one()


def count_open(session: Session, *, clinic_id: uuid.UUID) -> int:
    """Sidebar badge: how many still need a look right now."""
    return session.execute(
        select(func.count())
        .select_from(UnmatchedMessage)
        .where(
            UnmatchedMessage.clinic_id == clinic_id,
            UnmatchedMessage.status == "open",
        )
    ).scalar_one()
