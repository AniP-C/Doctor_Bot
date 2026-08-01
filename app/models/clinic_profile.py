"""Patient-visible clinic facts (Session 4): timings, address, services.

These answer menu items 2 and 3, and the hard rule (master plan guardrail)
is: this content is operator-entered and served verbatim — NEVER
AI-generated, never paraphrased. Formatting is the only transformation
between this table and the patient.

Kept separate from `clinics` on purpose: `clinics` is the pre-tenant
registry (outside RLS, read before a tenant context exists), while the
profile is tenant content read inside a tenant_session — so this table IS
under RLS like every other clinic-data table.

Shapes (validated by scripts/set_clinic_profile.py on the way in):
- timings:  {"mon": [["09:00","13:00"], ["17:00","20:00"]], ..., "sun": []}
            — list of [open, close] ranges per weekday; empty list = closed.
            Split morning/evening shifts are the norm for Indian clinics.
- services: [{"name": "Eye checkup", "description": "..."}, ...]
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONPayload


class ClinicProfile(Base):
    __tablename__ = "clinic_profiles"

    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), primary_key=True
    )
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Google Maps link for the clinic — shown with the address when a patient
    # asks for directions/location. Operator-entered, sent verbatim.
    maps_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    timings: Mapped[dict[str, Any] | None] = mapped_column(JSONPayload, nullable=True)
    services: Mapped[list[Any] | None] = mapped_column(JSONPayload, nullable=True)
    # The clinic's Google review link — sent on a positive tap in the
    # two-step review flow (app/scheduling/reviews.py). Nullable; unset means
    # that flow logs a warning and skips the link until an operator sets one.
    google_review_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    def __repr__(self) -> str:
        return f"<ClinicProfile clinic={self.clinic_id}>"
