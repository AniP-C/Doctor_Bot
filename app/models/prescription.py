"""Prescription records (Session 9 dashboard, patient history).

Structured MANUAL entry only — the doctor types the medicines/dose as free
text. No OCR / photo-parsing (explicitly a v2 item per the master plan). A
photo or PDF may be attached for the record, but it is ALWAYS optional: a
prescription saves fine with no attachment.

The attachment is stored on disk and referenced by an unguessable filename;
its content is never surfaced in WhatsApp (that would breach the "no clinical
content in chat" guardrail — prescriptions are delivered via the separate
signed-PDF flow, not this record).
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Prescription(Base):
    __tablename__ = "prescriptions"
    __table_args__ = (
        Index("ix_prescriptions_clinic_patient", "clinic_id", "patient_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    # Doctor's free-text entry, verbatim (e.g. "Metformin 500mg 1-0-1, 10 days").
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # Optional stored attachment (UUID filename under media/); None = none.
    attachment_path: Mapped[str | None] = mapped_column(String(200), nullable=True)
    entered_by: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<Prescription {self.id} patient={self.patient_id}>"
