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
    """Any clinic (active or not) by its WhatsApp number. Used by the internal
    API / admin tooling, which must still find a deactivated clinic to manage
    it (reactivate, inspect). NOT for webhook routing — see the active-only
    variant below."""
    return session.execute(
        select(Clinic).where(Clinic.whatsapp_number == whatsapp_number)
    ).scalar_one_or_none()


def get_active_clinic_by_whatsapp_number(
    session: Session, whatsapp_number: str
) -> Clinic | None:
    """How the webhook resolves which tenant an inbound message belongs to
    (the `To` number), *before* any tenant-scoped work starts. A deactivated
    ("removed") clinic resolves to None here — identical to an unregistered
    number, so inbound messages are silently dropped and no reply is sent."""
    return session.execute(
        select(Clinic).where(
            Clinic.whatsapp_number == whatsapp_number, Clinic.is_active.is_(True)
        )
    ).scalar_one_or_none()


def get_clinic_by_dashboard_token(session: Session, token: str) -> Clinic | None:
    """Resolve a per-clinic dashboard token to its clinic. Empty tokens never
    match (guards against an unset column matching an empty bearer)."""
    if not token:
        return None
    return session.execute(
        select(Clinic).where(Clinic.dashboard_token == token)
    ).scalar_one_or_none()


def get_clinic_by_verify_token(session: Session, token: str) -> Clinic | None:
    """Resolve a per-clinic Meta webhook verify token (GET handshake) to its
    clinic. Empty tokens never match."""
    if not token:
        return None
    return session.execute(
        select(Clinic).where(Clinic.meta_verify_token == token).limit(1)
    ).scalars().first()


def has_any_dashboard_token(session: Session) -> bool:
    """True if at least one clinic has a per-clinic dashboard token. Lets the
    internal API stay 'configured' (401 on a bad token) even when the shared
    admin token is unset — otherwise a clinic-token-only deployment would
    fail closed with 503."""
    return (
        session.execute(
            select(Clinic.id).where(Clinic.dashboard_token.is_not(None)).limit(1)
        ).first()
        is not None
    )


def set_dashboard_token(session: Session, clinic: Clinic, token: str) -> Clinic:
    """Operator action (scripts/set_clinic_token.py): assign/rotate a clinic's
    dashboard token."""
    clinic.dashboard_token = token
    session.flush()
    return clinic


def set_whatsapp_config(
    session: Session,
    clinic: Clinic,
    *,
    meta_phone_number_id: str | None = None,
    meta_access_token: str | None = None,
    meta_app_secret: str | None = None,
    meta_verify_token: str | None = None,
) -> Clinic:
    """Set this clinic's own Meta WhatsApp credentials. Empty string clears a
    field (fall back to the shared default); None leaves it unchanged (so a
    secret can be kept while editing another field). phone_number_id + token
    control sending; app_secret + verify_token let the clinic live under its
    OWN Meta app (per-clinic inbound webhook verification)."""
    if meta_phone_number_id is not None:
        clinic.meta_phone_number_id = meta_phone_number_id.strip() or None
    if meta_access_token is not None:
        clinic.meta_access_token = meta_access_token.strip() or None
    if meta_app_secret is not None:
        clinic.meta_app_secret = meta_app_secret.strip() or None
    if meta_verify_token is not None:
        clinic.meta_verify_token = meta_verify_token.strip() or None
    session.flush()
    return clinic


def list_clinics(session: Session, *, active_only: bool = False) -> list[Clinic]:
    """Registry scan for cross-tenant workers (the reminder engine iterates
    clinics, then opens a tenant_session per clinic — RLS stays intact) and
    for the admin dashboard's clinic list. `active_only=True` excludes
    deactivated ("removed") clinics — the reminder engine and any other
    outbound-sending worker must pass this so a removed clinic never sends."""
    stmt = select(Clinic).order_by(Clinic.created_at)
    if active_only:
        stmt = stmt.where(Clinic.is_active.is_(True))
    return list(session.execute(stmt).scalars())


def deactivate_clinic(session: Session, clinic: Clinic) -> Clinic:
    """'Remove' a clinic (soft delete): inbound routing and reminders stop
    treating it as configured, but no data is touched. Reversible."""
    clinic.is_active = False
    session.flush()
    return clinic


def reactivate_clinic(session: Session, clinic: Clinic) -> Clinic:
    clinic.is_active = True
    session.flush()
    return clinic
