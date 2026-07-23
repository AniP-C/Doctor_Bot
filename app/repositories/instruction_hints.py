"""Per-clinic custom instruction chips (Session 9).

The fixed Hindi/Hinglish presets live in the UI; this table only holds the
extras a clinic typed via "+ Add your own", so they reappear as chips.
"""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ClinicInstructionHint


def list_hints(session: Session, *, clinic_id: uuid.UUID) -> list[ClinicInstructionHint]:
    return list(
        session.execute(
            select(ClinicInstructionHint)
            .where(ClinicInstructionHint.clinic_id == clinic_id)
            .order_by(ClinicInstructionHint.created_at)
        ).scalars()
    )


def add_hint(
    session: Session, *, clinic_id: uuid.UUID, text: str
) -> ClinicInstructionHint:
    """Idempotent: re-adding an existing chip returns the existing row rather
    than tripping the (clinic_id, text) unique constraint."""
    text = text.strip()
    existing = session.execute(
        select(ClinicInstructionHint).where(
            ClinicInstructionHint.clinic_id == clinic_id,
            ClinicInstructionHint.text == text,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    hint = ClinicInstructionHint(clinic_id=clinic_id, text=text)
    session.add(hint)
    session.flush()
    return hint
