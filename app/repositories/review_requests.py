"""ReviewRequest access — the two-step Google Review flow's own lifecycle
(app/scheduling/reviews.py), separate from the ScheduledReminder row that
triggers step 1."""
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ReviewRequest


def create(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    appointment_id: uuid.UUID,
) -> ReviewRequest:
    row = ReviewRequest(
        clinic_id=clinic_id,
        patient_id=patient_id,
        appointment_id=appointment_id,
        status="scheduled",
    )
    session.add(row)
    session.flush()
    return row


def get(
    session: Session, *, clinic_id: uuid.UUID, request_id: uuid.UUID
) -> ReviewRequest | None:
    return session.execute(
        select(ReviewRequest).where(
            ReviewRequest.clinic_id == clinic_id, ReviewRequest.id == request_id
        )
    ).scalar_one_or_none()


def get_by_appointment(
    session: Session, *, clinic_id: uuid.UUID, appointment_id: uuid.UUID
) -> ReviewRequest | None:
    return session.execute(
        select(ReviewRequest).where(
            ReviewRequest.clinic_id == clinic_id,
            ReviewRequest.appointment_id == appointment_id,
        )
    ).scalar_one_or_none()


def latest_step1_sent_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID
) -> ReviewRequest | None:
    """What a review:good/mid/bad tap resolves — the most recent step-1 ask
    this patient hasn't answered yet."""
    return session.execute(
        select(ReviewRequest)
        .where(
            ReviewRequest.clinic_id == clinic_id,
            ReviewRequest.patient_id == patient_id,
            ReviewRequest.status == "step1_sent",
        )
        .order_by(ReviewRequest.step1_sent_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def list_awaiting_staff(
    session: Session, *, clinic_id: uuid.UUID, limit: int = 100
) -> list[ReviewRequest]:
    """The dashboard's manual-send queue: asks that couldn't auto-send
    because the reply window was closed at the 3h mark."""
    return list(
        session.execute(
            select(ReviewRequest)
            .where(
                ReviewRequest.clinic_id == clinic_id,
                ReviewRequest.status == "awaiting_staff",
            )
            .order_by(ReviewRequest.created_at.desc())
            .limit(limit)
        ).scalars()
    )


def mark_step1_sent(session: Session, row: ReviewRequest, *, when: datetime) -> None:
    row.status = "step1_sent"
    row.step1_sent_at = when
    session.flush()


def mark_awaiting_staff(session: Session, row: ReviewRequest) -> None:
    row.status = "awaiting_staff"
    session.flush()


def mark_resolved(session: Session, row: ReviewRequest, *, status: str, when: datetime) -> None:
    row.status = status
    row.resolved_at = when
    session.flush()


def mark_skipped(session: Session, row: ReviewRequest) -> None:
    row.status = "skipped"
    session.flush()
