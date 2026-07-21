"""ScheduledReminder access (Session 7)."""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ScheduledReminder


def schedule_reminder(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    kind: str,
    payload: dict[str, Any],
    send_at: datetime,
    ref_id: uuid.UUID | None = None,
) -> ScheduledReminder:
    reminder = ScheduledReminder(
        clinic_id=clinic_id,
        patient_id=patient_id,
        kind=kind,
        payload=payload,
        send_at=send_at,
        status="pending",
        ref_id=ref_id,
    )
    session.add(reminder)
    session.flush()
    return reminder


def due_pending(
    session: Session, *, clinic_id: uuid.UUID, now: datetime, limit: int = 100
) -> list[ScheduledReminder]:
    return list(
        session.execute(
            select(ScheduledReminder)
            .where(
                ScheduledReminder.clinic_id == clinic_id,
                ScheduledReminder.status == "pending",
                ScheduledReminder.send_at <= now,
            )
            .order_by(ScheduledReminder.send_at)
            .limit(limit)
        ).scalars()
    )


def pending_for_ref(
    session: Session, *, clinic_id: uuid.UUID, ref_id: uuid.UUID
) -> list[ScheduledReminder]:
    return list(
        session.execute(
            select(ScheduledReminder).where(
                ScheduledReminder.clinic_id == clinic_id,
                ScheduledReminder.ref_id == ref_id,
                ScheduledReminder.status == "pending",
            )
        ).scalars()
    )


def cancel_pending_for_ref(
    session: Session, *, clinic_id: uuid.UUID, ref_id: uuid.UUID
) -> int:
    """Cancel every pending reminder tied to an appointment/regimen/broadcast."""
    pending = pending_for_ref(session, clinic_id=clinic_id, ref_id=ref_id)
    for reminder in pending:
        reminder.status = "cancelled"
    session.flush()
    return len(pending)


def cancel_all_pending_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID
) -> int:
    """STOP support (Session 15): silence everything scheduled for a patient."""
    pending = list(
        session.execute(
            select(ScheduledReminder).where(
                ScheduledReminder.clinic_id == clinic_id,
                ScheduledReminder.patient_id == patient_id,
                ScheduledReminder.status == "pending",
            )
        ).scalars()
    )
    for reminder in pending:
        reminder.status = "cancelled"
    session.flush()
    return len(pending)


def count_pending(session: Session, *, clinic_id: uuid.UUID) -> int:
    """Dashboard overview card (Session 9)."""
    return session.execute(
        select(func.count())
        .select_from(ScheduledReminder)
        .where(
            ScheduledReminder.clinic_id == clinic_id,
            ScheduledReminder.status == "pending",
        )
    ).scalar_one()


def list_pending_for_patient(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID, limit: int = 20
) -> list[ScheduledReminder]:
    """Patient detail view (Session 9): what's queued to go out, soonest first."""
    return list(
        session.execute(
            select(ScheduledReminder)
            .where(
                ScheduledReminder.clinic_id == clinic_id,
                ScheduledReminder.patient_id == patient_id,
                ScheduledReminder.status == "pending",
            )
            .order_by(ScheduledReminder.send_at)
            .limit(limit)
        ).scalars()
    )


def list_for_ref(
    session: Session, *, clinic_id: uuid.UUID, ref_id: uuid.UUID
) -> list[ScheduledReminder]:
    return list(
        session.execute(
            select(ScheduledReminder)
            .where(
                ScheduledReminder.clinic_id == clinic_id,
                ScheduledReminder.ref_id == ref_id,
            )
            .order_by(ScheduledReminder.created_at)
        ).scalars()
    )
