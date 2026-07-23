"""A patient, always scoped to one clinic.

The same human messaging two different clinics is two Patient rows — tenants
never share patient data. Hence the (clinic_id, phone_e164) unique constraint
rather than a global unique phone.

source/campaign are *first-touch* attribution from the `[ref:…]` token
(Session 2): written once at creation, never overwritten by later contacts.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Patient(Base):
    __tablename__ = "patients"
    __table_args__ = (
        UniqueConstraint("clinic_id", "phone_e164", name="uq_patients_clinic_phone"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False, index=True
    )
    phone_e164: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Staff-entered on the dashboard (Session 9 history view). Age not DOB:
    # the master plan asks for age, and clinics rarely hold a patient's DOB.
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    campaign: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Stamped on every inbound WhatsApp message (see identity.ensure_patient).
    # Drives the dashboard's "can staff message this patient right now?"
    # indicator — WhatsApp only allows free-form replies within 24h of this.
    last_inbound_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # First time staff marked one of their appointments "visited". NULL =
    # they've only interacted over WhatsApp so far — such people appear in
    # the Appointments tab but not the (default) Patients tab.
    first_visited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:
        return f"<Patient {self.id} clinic={self.clinic_id}>"
