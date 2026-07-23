"""Free-text messages the intent layer couldn't classify (Session 5).

This is the review queue that tells us what patients actually ask — it
feeds the keyword rules and, later, the v2 LLM classifier's evaluation set.

Deliberately a separate table and NOT audit-log entries: it stores raw
patient text (which may mention health matters), so it must be deletable
under a retention schedule (Session 15 sets it) — the audit log is
immutable and never holds message bodies.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

UNMATCHED_STATUSES = ("open", "handled")


class UnmatchedMessage(Base):
    __tablename__ = "unmatched_messages"
    __table_args__ = (
        Index("ix_unmatched_messages_clinic_created", "clinic_id", "created_at"),
        Index("ix_unmatched_messages_clinic_status", "clinic_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    # Token-stripped text (the [ref:…] token never reaches review queues).
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # Provider message id, for cross-referencing while debugging.
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # open = still needs a look; handled = staff resolved it (replied, called
    # the patient, or otherwise dealt with it). Without this the queue never
    # shrank — replying left the item looking identical to an unanswered one.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<UnmatchedMessage clinic={self.clinic_id} at {self.created_at}>"
