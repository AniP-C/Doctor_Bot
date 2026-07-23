"""Medicine regimens (Session 8) — structured receptionist entry ONLY.

Prescription OCR / photo entry is explicitly deferred to v2 (master plan
Phase 4); nothing in this table is ever AI-inferred. The optional `note`
("take with food") is included in reminder texts verbatim and only if the
receptionist typed it.

`times` is a JSON list of clinic-local "HH:MM" strings; occurrences are
expanded into `scheduled_reminders` rows (kind=medicine, ref_id=regimen id)
at entry time, capped at MEDICINE_REMINDER_HORIZON_DAYS.
"""
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONPayload


class MedicineRegimen(Base):
    __tablename__ = "medicine_regimens"
    __table_args__ = (
        Index("ix_medicine_regimens_clinic_patient", "clinic_id", "patient_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    medicine_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # Optional since Session 9: clinics asked to drop the mandatory mg field —
    # the schedule + instruction note carry the actionable info, and dose (when
    # it matters) goes in the free-text prescription record instead.
    dose: Mapped[str | None] = mapped_column(String(64), nullable=True)
    times: Mapped[list[Any]] = mapped_column(JSONPayload, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    entered_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<MedicineRegimen {self.id} patient={self.patient_id}>"
