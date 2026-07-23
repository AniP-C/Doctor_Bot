"""Reception handoff requests — the staff-visible "Talk to reception" inbox.

When a patient picks "Talk to reception" and types a message, we store the
message text here so staff can see and reply to it from the dashboard. Modeled
on unmatched_messages: it holds RAW patient text (which may mention health
matters), so — like that table — it lives OUTSIDE the immutable audit log and
is retention-deletable. The audit log still gets an id-only
`reception_handoff_requested` event for the permanent trail.

Statuses:
- open     awaiting staff action
- handled  a staff member replied / marked it done
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

RECEPTION_STATUSES = ("open", "handled")


class ReceptionRequest(Base):
    __tablename__ = "reception_requests"
    __table_args__ = (
        Index("ix_reception_requests_clinic_status", "clinic_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    # Token-stripped patient message text (the [ref:…] token never reaches here).
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    # Provider message id, for cross-referencing while debugging.
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<ReceptionRequest clinic={self.clinic_id} {self.status}>"
