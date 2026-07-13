"""Clinic profile access (Session 4). Content is operator-entered via
scripts/set_clinic_profile.py; handlers only ever read.
"""
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.models import ClinicProfile


def upsert_profile(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    address: str | None = None,
    timings: dict[str, Any] | None = None,
    services: list[Any] | None = None,
) -> ClinicProfile:
    """Create or partially update the clinic's profile. Only the fields
    passed (non-None) change — this doubles as the POC admin edit path."""
    profile = session.get(ClinicProfile, clinic_id)
    if profile is None:
        profile = ClinicProfile(clinic_id=clinic_id)
        session.add(profile)
    if address is not None:
        profile.address = address
    if timings is not None:
        profile.timings = timings
    if services is not None:
        profile.services = services
    session.flush()
    return profile


def get_profile(session: Session, *, clinic_id: uuid.UUID) -> ClinicProfile | None:
    return session.get(ClinicProfile, clinic_id)
