"""Consent capture and checks.

record_consent() is the single write path for consent (Session 2 calls it on
first contact). Revocation (STOP) is formalized in Session 15 — but every
send-path built before then must still gate on has_active_consent().
"""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ConsentRecord


def record_consent(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    consent_type: str,
    channel: str,
    raw_context: str | None = None,
) -> ConsentRecord:
    """Log a consent grant. raw_context should say what triggered it, e.g.
    the verbatim first inbound message — every grant must be auditable."""
    record = ConsentRecord(
        clinic_id=clinic_id,
        patient_id=patient_id,
        consent_type=consent_type,
        channel=channel,
        raw_context=raw_context,
    )
    session.add(record)
    session.flush()
    return record


def has_active_consent(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    patient_id: uuid.UUID,
    consent_type: str,
) -> bool:
    """Active = granted and not revoked. Check this before ANY outbound send
    of the given type (service vs marketing are separate consents)."""
    record = session.execute(
        select(ConsentRecord.id)
        .where(
            ConsentRecord.clinic_id == clinic_id,
            ConsentRecord.patient_id == patient_id,
            ConsentRecord.consent_type == consent_type,
            ConsentRecord.revoked_at.is_(None),
        )
        .limit(1)
    ).scalar_one_or_none()
    return record is not None


def list_consents(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID
) -> list[ConsentRecord]:
    return list(
        session.execute(
            select(ConsentRecord)
            .where(
                ConsentRecord.clinic_id == clinic_id,
                ConsentRecord.patient_id == patient_id,
            )
            .order_by(ConsentRecord.granted_at)
        ).scalars()
    )
