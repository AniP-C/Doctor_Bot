"""A report waiting to be delivered once a patient reopens the WhatsApp
reply window by tapping the "Send Report Here" quick-reply button on the
portal_report_alert template (see app/internal_api.py notify_report_ready).

One row per upload made while the window was closed. stored_filename is
nullable: a template can also carry a text-only "your report is ready" doorbell
notice with nothing to attach.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

PENDING_REPORT_STATUSES = ("pending", "delivered")


class PendingReportDelivery(Base):
    __tablename__ = "pending_report_deliveries"
    __table_args__ = (
        Index(
            "ix_pending_report_deliveries_clinic_patient_status",
            "clinic_id", "patient_id", "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    stored_filename: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:
        return f"<PendingReportDelivery {self.id} {self.status}>"
