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
    google_review_url: str | None = None,
    maps_url: str | None = None,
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
    if google_review_url is not None:
        profile.google_review_url = google_review_url
    if maps_url is not None:
        profile.maps_url = maps_url
    session.flush()
    return profile


def save_profile(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    address: str | None,
    timings: dict[str, Any] | None,
    services: list[Any] | None,
    google_review_url: str | None,
    maps_url: str | None,
) -> ClinicProfile:
    """Full-form save from the dashboard knowledge-base editor: EVERY field is
    set to exactly what was submitted, so clearing a field in the form clears
    it in the DB (unlike upsert_profile, which only touches non-None fields for
    the CLI partial-edit path)."""
    profile = session.get(ClinicProfile, clinic_id)
    if profile is None:
        profile = ClinicProfile(clinic_id=clinic_id)
        session.add(profile)
    profile.address = address
    profile.timings = timings
    profile.services = services
    profile.google_review_url = google_review_url
    profile.maps_url = maps_url
    session.flush()
    return profile


def get_profile(session: Session, *, clinic_id: uuid.UUID) -> ClinicProfile | None:
    return session.get(ClinicProfile, clinic_id)
