"""PendingReportDelivery access: created when a report is uploaded outside
the WhatsApp reply window (a template goes out instead); resolved when the
patient taps the template's button and the file is actually delivered."""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PendingReportDelivery


def create(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    stored_filename: str | None,
) -> PendingReportDelivery:
    row = PendingReportDelivery(
        clinic_id=clinic_id,
        patient_id=patient_id,
        stored_filename=stored_filename,
        status="pending",
    )
    session.add(row)
    session.flush()
    return row


def latest_pending_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID
) -> PendingReportDelivery | None:
    """What a tap on the template's "Send Report Here" button resolves — the
    most recent undelivered upload for this patient."""
    return session.execute(
        select(PendingReportDelivery)
        .where(
            PendingReportDelivery.clinic_id == clinic_id,
            PendingReportDelivery.patient_id == patient_id,
            PendingReportDelivery.status == "pending",
        )
        .order_by(PendingReportDelivery.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def mark_delivered(session: Session, row: PendingReportDelivery, *, when) -> None:
    row.status = "delivered"
    row.delivered_at = when
    session.flush()
