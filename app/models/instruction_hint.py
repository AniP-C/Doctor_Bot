"""Reusable medicine-instruction chips (Session 9 dashboard).

The form ships a fixed set of Hindi/Hinglish presets (defined in the UI, not
here). When a doctor types a custom instruction via "+ Add your own", we
persist it per-clinic so it comes back as a tappable chip next time — a small
convenience store, never AI-generated, always clinic-scoped.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ClinicInstructionHint(Base):
    __tablename__ = "clinic_instruction_hints"
    __table_args__ = (
        UniqueConstraint("clinic_id", "text", name="uq_instruction_hint_clinic_text"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False, index=True
    )
    # The instruction as it will appear to the patient, verbatim (e.g.
    # "Doodh ke saath"). No English gloss stored — that's UI-only help.
    text: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<ClinicInstructionHint clinic={self.clinic_id} {self.text!r}>"
