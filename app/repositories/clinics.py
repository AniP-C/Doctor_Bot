"""Clinic (tenant registry) access.

Note: creating a clinic is an *operator* action (us onboarding a clinic),
never something a patient-facing handler does. Pre-generate the id when you
need to open a tenant_session for follow-up writes in the same breath.
"""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Clinic


def create_clinic(
    session: Session,
    *,
    name: str,
    whatsapp_number: str,
    timezone: str = "Asia/Kolkata",
    clinic_id: uuid.UUID | None = None,
) -> Clinic:
    clinic = Clinic(
        id=clinic_id or uuid.uuid4(),
        name=name,
        whatsapp_number=whatsapp_number,
        timezone=timezone,
    )
    session.add(clinic)
    session.flush()
    return clinic


def get_clinic(session: Session, clinic_id: uuid.UUID) -> Clinic | None:
    return session.get(Clinic, clinic_id)


def get_clinic_by_whatsapp_number(session: Session, whatsapp_number: str) -> Clinic | None:
    """How the webhook resolves which tenant an inbound message belongs to
    (the `To` number), *before* any tenant-scoped work starts."""
    return session.execute(
        select(Clinic).where(Clinic.whatsapp_number == whatsapp_number)
    ).scalar_one_or_none()


def list_clinics(session: Session) -> list[Clinic]:
    """Registry scan for cross-tenant workers (the reminder engine iterates
    clinics, then opens a tenant_session per clinic — RLS stays intact)."""
    return list(session.execute(select(Clinic).order_by(Clinic.created_at)).scalars())
