"""Follow-up records (Session 9 dashboard, patient history).

A lightweight "check back on this patient" note the doctor jots down — a
due date and/or a note, both optional, nothing blocking. It's a clinic-side
record; it does not itself message the patient (a report-ready / reminder
send is a separate, explicit action), so nothing here can surprise a patient.
"""
import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Index, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

FOLLOW_UP_STATUSES = ("open", "done")

FollowUpStatus = Enum(
    *FOLLOW_UP_STATUSES,
    name="follow_up_status",
    native_enum=False,
    create_constraint=True,
    validate_strings=True,
)


class FollowUp(Base):
    __tablename__ = "follow_ups"
    __table_args__ = (
        Index("ix_follow_ups_clinic_patient", "clinic_id", "patient_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(FollowUpStatus, nullable=False, default="open")
    entered_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<FollowUp {self.id} patient={self.patient_id} due={self.due_date}>"
