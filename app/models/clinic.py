"""The tenant. One row per clinic; one dedicated WhatsApp number per clinic
(master plan guardrail #7), hence the unique constraint.

`clinics` is the tenant *registry*: it holds no patient data and must be
readable before a tenant context exists (the webhook resolves "which clinic
does this inbound number belong to?" first, then sets the tenant variable).
So RLS applies to the patient-data tables, not to this one — see
docs/architecture.md.
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Clinic(Base):
    __tablename__ = "clinics"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # E.164, no "whatsapp:" prefix — channel adapters own prefixes.
    whatsapp_number: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    # Per-clinic dashboard bearer token (multi-clinic isolation): a login with
    # this token is scoped to THIS clinic only. The shared INTERNAL_API_TOKEN
    # stays the admin token (all clinics). Nullable until an operator sets one.
    dashboard_token: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True
    )
    # Per-clinic Meta WhatsApp Cloud API credentials. When set, this clinic
    # sends from its OWN WhatsApp number (its phone_number_id, optionally its
    # own access token); when NULL it falls back to the shared number in .env
    # (settings.meta_*), so existing single-number setups are unchanged. The
    # token is a secret — never returned by the API. App secret + verify token
    # stay global (one Meta app / one webhook is the supported model).
    meta_phone_number_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    meta_access_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    # For a clinic whose number is under its OWN Meta app: the app's App Secret
    # (verifies that clinic's inbound webhook signatures) and, optionally, its
    # own GET-handshake verify token. NULL → fall back to the global .env values
    # (same Meta app for everyone). Both are secrets — never returned by the API.
    meta_app_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta_verify_token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Kolkata")
    # "Removing" a clinic is a soft delete: inbound webhook resolution and the
    # reminder engine both skip inactive clinics (identical to an unregistered
    # number — no reply, no sends), but every row (patients, appointments,
    # audit log) stays intact and reversible via reactivation. A real delete
    # would either cascade-destroy patient/audit history or leave orphans;
    # this is the same "no hard deletes of patient-adjacent data" principle
    # the rest of the app follows (see audit log, patients).
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return f"<Clinic {self.id} {self.name!r} active={self.is_active}>"
