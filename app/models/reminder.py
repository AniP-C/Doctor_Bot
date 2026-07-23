"""Scheduled outbound messages (Session 7) — the generic engine that
appointment reminders (7), medicine reminders (8), review follow-ups (11)
and broadcasts (12) all ride on.

payload is the message content + kind-specific facts, e.g.
{"text": "...", "appointment_id": "..."}. ref_id links back to whatever
caused the reminder (appointment / regimen / broadcast id) so a state
change there can cancel the pending sends in one query.
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONPayload

REMINDER_KINDS = ("appointment", "medicine", "follow_up", "broadcast", "review_request")
REMINDER_STATUSES = ("pending", "sent", "failed", "cancelled")

ReminderKind = Enum(
    *REMINDER_KINDS,
    name="reminder_kind",
    native_enum=False,
    create_constraint=True,
    validate_strings=True,
)
ReminderStatus = Enum(
    *REMINDER_STATUSES,
    name="reminder_status",
    native_enum=False,
    create_constraint=True,
    validate_strings=True,
)


class ScheduledReminder(Base):
    __tablename__ = "scheduled_reminders"
    __table_args__ = (
        Index("ix_scheduled_reminders_status_send_at", "status", "send_at"),
        Index("ix_scheduled_reminders_clinic_patient", "clinic_id", "patient_id"),
        Index("ix_scheduled_reminders_ref", "ref_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(ReminderKind, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONPayload, nullable=False)
    send_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(ReminderStatus, nullable=False, default="pending")
    # What produced this reminder (appointment/regimen/broadcast id).
    ref_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<ScheduledReminder {self.kind} {self.status} at {self.send_at}>"
