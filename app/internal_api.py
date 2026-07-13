"""Internal (clinic-staff-facing) HTTP API — Session 8 onward.

POC auth: a single shared bearer token (INTERNAL_API_TOKEN) checked with a
constant-time compare. Endpoints 503 when the token isn't configured, so an
unconfigured deployment fails closed. A real staff-auth story (per-user,
roles) arrives with the clinic dashboard (Phase 3).

These endpoints are for receptionists/operators, never patients — patient
interaction happens only over WhatsApp.
"""
import re
import secrets
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from app.config import settings
from app.db import get_session_factory, tenant_session
from app.repositories import audit, clinics, consents, patients, regimens, reminders
from app.scheduling.medicine import schedule_regimen_reminders

router = APIRouter(prefix="/internal", tags=["internal"])

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def get_db_factory():
    """Session factory as a dependency so tests can override it."""
    return get_session_factory()


def require_internal_token(authorization: str = Header(default="")) -> None:
    if not settings.internal_api_token:
        raise HTTPException(status_code=503, detail="Internal API not configured")
    provided = authorization.removeprefix("Bearer ").strip()
    if not provided or not secrets.compare_digest(
        provided, settings.internal_api_token
    ):
        raise HTTPException(status_code=401, detail="Invalid internal token")


def _resolve_clinic(factory, whatsapp_number: str):
    with factory() as session:
        clinic = clinics.get_clinic_by_whatsapp_number(session, whatsapp_number)
    if clinic is None:
        raise HTTPException(status_code=404, detail="Unknown clinic number")
    return clinic


# --- Session 8: medicine regimens ---------------------------------------------


class RegimenCreate(BaseModel):
    clinic_whatsapp_number: str
    patient_phone: str
    medicine_name: str = Field(min_length=1, max_length=128)
    dose: str = Field(min_length=1, max_length=64)
    times: list[str] = Field(min_length=1, max_length=8)
    start_date: date
    end_date: date | None = None
    note: str | None = Field(default=None, max_length=500)
    entered_by: str = Field(min_length=1, max_length=64)

    @field_validator("times")
    @classmethod
    def _times_are_hhmm(cls, value: list[str]) -> list[str]:
        for item in value:
            if not _HHMM_RE.match(item):
                raise ValueError(f"times must be 24h HH:MM, got {item!r}")
        return value

    @model_validator(mode="after")
    def _dates_ordered(self):
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date")
        return self


class RegimenEnd(BaseModel):
    clinic_whatsapp_number: str


@router.post("/regimens", dependencies=[Depends(require_internal_token)])
def create_regimen(body: RegimenCreate, factory=Depends(get_db_factory)) -> dict:
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number)

    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=body.patient_phone
        )
        if patient is None:
            raise HTTPException(status_code=404, detail="Unknown patient phone")
        if not consents.has_active_consent(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            consent_type="service",
        ):
            raise HTTPException(
                status_code=409, detail="Patient has no active service consent"
            )

        regimen = regimens.create_regimen(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            medicine_name=body.medicine_name,
            dose=body.dose,
            times=body.times,
            start_date=body.start_date,
            end_date=body.end_date,
            note=body.note,
            entered_by=body.entered_by,
        )
        scheduled, capped = schedule_regimen_reminders(
            session, clinic=clinic, patient=patient, regimen=regimen
        )
        # Medicine names are clinical content — they stay OUT of the
        # immutable audit log (facts/ids only).
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="regimen_created",
            payload={
                "regimen_id": str(regimen.id),
                "reminders_scheduled": scheduled,
                "entered_by": body.entered_by,
            },
        )
        return {
            "regimen_id": str(regimen.id),
            "reminders_scheduled": scheduled,
            "horizon_capped": capped,
        }


@router.post("/regimens/{regimen_id}/end", dependencies=[Depends(require_internal_token)])
def end_regimen(regimen_id: str, body: RegimenEnd, factory=Depends(get_db_factory)) -> dict:
    import uuid as _uuid

    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number)
    with tenant_session(clinic.id, session_factory=factory) as session:
        regimen = regimens.get_regimen(
            session, clinic_id=clinic.id, regimen_id=_uuid.UUID(regimen_id)
        )
        if regimen is None:
            raise HTTPException(status_code=404, detail="Unknown regimen")
        today_local = datetime.now(ZoneInfo(clinic.timezone)).date()
        regimens.end_regimen(session, regimen, end_date=today_local)
        cancelled = reminders.cancel_pending_for_ref(
            session, clinic_id=clinic.id, ref_id=regimen.id
        )
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=regimen.patient_id,
            event_type="regimen_ended",
            payload={"regimen_id": str(regimen.id), "reminders_cancelled": cancelled},
        )
        return {"regimen_id": str(regimen.id), "reminders_cancelled": cancelled}
