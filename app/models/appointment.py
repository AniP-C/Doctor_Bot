"""Appointments (Session 6).

One row per active appointment; reschedules update the row (status →
`rescheduled`) rather than spawning new rows, so "the patient's upcoming
appointment" is always a single record. Every transition is audit-logged.

slot_start/slot_end are stored UTC; display converts to Clinic.timezone.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

APPOINTMENT_STATUSES = ("booked", "rescheduled", "cancelled", "completed")
# Statuses that occupy a slot / count as "upcoming".
ACTIVE_STATUSES = ("booked", "rescheduled")

AppointmentStatus = Enum(
    *APPOINTMENT_STATUSES,
    name="appointment_status",
    native_enum=False,
    create_constraint=True,
    validate_strings=True,
)


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        Index("ix_appointments_clinic_patient", "clinic_id", "patient_id"),
        Index("ix_appointments_clinic_slot", "clinic_id", "slot_start"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    slot_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    slot_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(AppointmentStatus, nullable=False, default="booked")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<Appointment {self.id} {self.status} {self.slot_start}>"
