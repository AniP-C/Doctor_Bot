"""Append-only audit log — a DPDP requirement, not a nice-to-have.

Append-only is enforced at three levels:
1. The repository layer (app/repositories/audit.py) exposes no update/delete.
2. The ORM refuses: mapper events below raise on any update/delete flush.
3. In production Postgres, the app role should hold only INSERT/SELECT on
   this table (deployment concern — documented in docs/architecture.md).

payload is free-form JSON: keep it small, structured, and NEVER put clinical
content (diagnosis/results) in it — event facts only (ids, types, statuses).
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid, event, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONPayload


class AuditLogEntry(Base):
    __tablename__ = "audit_log_entries"
    __table_args__ = (
        Index("ix_audit_log_entries_clinic_created", "clinic_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=True
    )
    # e.g. "patient_created", "consent_granted", "reminder_sent". Each session
    # that introduces an event type lists it in docs/architecture.md.
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONPayload, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<AuditLogEntry {self.event_type} clinic={self.clinic_id}>"


@event.listens_for(AuditLogEntry, "before_update")
def _audit_no_update(mapper, connection, target) -> None:
    raise RuntimeError("AuditLogEntry is append-only: updates are not allowed")


@event.listens_for(AuditLogEntry, "before_delete")
def _audit_no_delete(mapper, connection, target) -> None:
    raise RuntimeError("AuditLogEntry is append-only: deletes are not allowed")
