"""Audit log access: log_event() and reads. Nothing else, by design —
the table is append-only (see app/models/audit.py for the enforcement).
"""
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLogEntry


def log_event(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any] | None = None,
    patient_id: uuid.UUID | None = None,
) -> AuditLogEntry:
    """payload holds event *facts* (ids, statuses) — never clinical content,
    never secrets. It ends up in an immutable table; write accordingly."""
    entry = AuditLogEntry(
        clinic_id=clinic_id,
        patient_id=patient_id,
        event_type=event_type,
        payload=payload,
    )
    session.add(entry)
    session.flush()
    return entry


def list_events(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    event_type: str | None = None,
    patient_id: uuid.UUID | None = None,
    limit: int = 100,
) -> list[AuditLogEntry]:
    query = select(AuditLogEntry).where(AuditLogEntry.clinic_id == clinic_id)
    if event_type is not None:
        query = query.where(AuditLogEntry.event_type == event_type)
    if patient_id is not None:
        query = query.where(AuditLogEntry.patient_id == patient_id)
    query = query.order_by(AuditLogEntry.created_at.desc()).limit(limit)
    return list(session.execute(query).scalars())
