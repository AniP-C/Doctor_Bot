"""Logged, timestamped consent — master plan guardrail #2.

`service` and `marketing` are separate consents (never inferred from each
other). A consent is *active* while revoked_at is NULL. Revocation (STOP,
Session 15) sets revoked_at rather than deleting — the history is evidence.

raw_context records *what triggered* the consent (e.g. the first inbound
message text), so every grant is auditable back to a concrete event.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

CONSENT_TYPES = ("service", "marketing")

# native_enum=False → plain VARCHAR + CHECK constraint. Portable across
# Postgres/SQLite and avoids ALTER TYPE migrations if a type is ever added.
# create_constraint/validate_strings default to False since SQLAlchemy 1.4,
# so both are opted into explicitly: bad values fail in Python AND in the DB.
ConsentType = Enum(
    *CONSENT_TYPES,
    name="consent_type",
    native_enum=False,
    create_constraint=True,
    validate_strings=True,
)


class ConsentRecord(Base):
    __tablename__ = "consent_records"
    __table_args__ = (
        Index("ix_consent_records_clinic_patient", "clinic_id", "patient_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    clinic_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("clinics.id"), nullable=False
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("patients.id"), nullable=False
    )
    consent_type: Mapped[str] = mapped_column(ConsentType, nullable=False)
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Which channel captured it ("twilio" | "meta" | later: "web", "paper").
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    raw_context: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<ConsentRecord {self.consent_type} patient={self.patient_id}>"
