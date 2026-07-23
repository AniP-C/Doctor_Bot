"""Medicine adherence check-ins (Session 9).

After each medicine reminder is *sent*, we schedule a short follow-up
("Did you take your medicine? Reply OK to confirm.") ~45 min later and track
whether the patient confirmed. One row per (sent dose reminder).

Statuses:
- awaiting    check-in open, no reply yet
- confirmed   patient tapped "Taken" / replied a confirmation → confirmed_at set
- skipped     patient tapped "Skipped" (an explicit skip, not silence)
- no_response window elapsed with no reply (logged, never nagged)

This is deliberately low-pressure: we record silence, we don't chase it.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ADHERENCE_STATUSES = ("awaiting", "confirmed", "no_response", "skipped")

AdherenceStatus = Enum(
    *ADHERENCE_STATUSES,
    name="adherence_status",
    native_enum=False,
    create_constraint=True,
    validate_strings=True,
)


class AdherenceCheckin(Base):
    __tablename__ = "adherence_checkins"
    __table_args__ = (
        Index("ix_adherence_clinic_patient", "clinic_id", "patient_id"),
        Index("ix_adherence_status", "status"),
        Index("ix_adherence_regimen", "regimen_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    regimen_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("medicine_regimens.id"), nullable=False
    )
    # The medicine reminder whose delivery triggered this check-in.
    dose_reminder_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    # The scheduled_reminder that carries the check-in message itself.
    checkin_reminder_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    status: Mapped[str] = mapped_column(
        AdherenceStatus, nullable=False, default="awaiting"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # When the check-in message actually went out (patient's reply window
    # starts here) and when they confirmed.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:
        return f"<AdherenceCheckin {self.status} patient={self.patient_id}>"
