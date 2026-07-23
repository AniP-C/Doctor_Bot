"""Two-step Google Review flow (app/scheduling/reviews.py).

Scheduled 3 hours after a "Mark visited" appointment completion, riding the
generic reminder engine (ScheduledReminder kind=review_request). This row
tracks the flow's own lifecycle across that send and the patient's reply,
since a single ScheduledReminder row only tracks the ask itself, not the
two-step conversation that follows.

Statuses:
- scheduled       waiting for its 3h send_at
- step1_sent      "how was your visit?" delivered, awaiting a tap
- positive        patient tapped a good rating -> sent the Google review link
- negative        patient tapped a mid/bad rating -> routed to reception instead
- awaiting_staff  the 3h mark hit with the reply window closed; per product
                   decision we do NOT force a paid template just to ask for a
                   review, so this sits here until staff manually send it
                   (dashboard) once the patient messages again
- skipped         staff explicitly chose not to ask
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

REVIEW_REQUEST_STATUSES = (
    "scheduled", "step1_sent", "positive", "negative", "awaiting_staff", "skipped",
)


class ReviewRequest(Base):
    __tablename__ = "review_requests"
    __table_args__ = (
        Index("ix_review_requests_clinic_patient", "clinic_id", "patient_id"),
        Index("ix_review_requests_clinic_status", "clinic_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    appointment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("appointments.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="scheduled")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    step1_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<ReviewRequest {self.id} {self.status}>"
