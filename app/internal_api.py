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
import uuid as uuid_mod
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator

from app.channels.base import OutboundMessage
from app.channels.factory import get_channel
from app.config import settings
from app.db import get_session_factory, tenant_session
from app.repositories import (
    audit,
    clinics,
    consents,
    patients,
    regimens,
    reminders,
    unmatched_messages,
)
from app.repositories import appointments as appointments_repo
from app.scheduling.medicine import schedule_regimen_reminders
from app.timeutil import ensure_utc, utcnow

router = APIRouter(prefix="/internal", tags=["internal"])

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Staff-uploaded report files, served under /media with unguessable names so
# Twilio can fetch them. Real object storage is a deployment concern, not a
# POC one.
MEDIA_DIR = Path("media")
ALLOWED_REPORT_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}
MAX_REPORT_BYTES = 10 * 1024 * 1024  # Twilio's WhatsApp media cap is 16 MB


def get_db_factory():
    """Session factory as a dependency so tests can override it."""
    return get_session_factory()


def get_messaging_channel():
    """Channel as a dependency so tests can substitute a FakeChannel."""
    return get_channel()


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


# --- Session 9: staff dashboard reads -----------------------------------------
# JSON for app/static/dashboard.html. Times go out as UTC ISO; the browser
# formats them in the clinic's timezone.


def _iso(dt: datetime | None) -> str | None:
    return ensure_utc(dt).isoformat() if dt is not None else None


def _patient_json(patient) -> dict:
    return {
        "id": str(patient.id),
        "phone": patient.phone_e164,
        "name": patient.name,
        "source": patient.source,
        "campaign": patient.campaign,
        "created_at": _iso(patient.created_at),
    }


def _appointment_json(appointment) -> dict:
    return {
        "id": str(appointment.id),
        "slot_start": _iso(appointment.slot_start),
        "slot_end": _iso(appointment.slot_end),
        "status": appointment.status,
    }


@router.get("/clinics", dependencies=[Depends(require_internal_token)])
def list_clinics_endpoint(factory=Depends(get_db_factory)) -> list[dict]:
    """The registry — feeds the dashboard's clinic picker."""
    with factory() as session:
        return [
            {
                "id": str(clinic.id),
                "name": clinic.name,
                "whatsapp_number": clinic.whatsapp_number,
                "timezone": clinic.timezone,
            }
            for clinic in clinics.list_clinics(session)
        ]


@router.get("/overview", dependencies=[Depends(require_internal_token)])
def overview(clinic_whatsapp_number: str, factory=Depends(get_db_factory)) -> dict:
    clinic = _resolve_clinic(factory, clinic_whatsapp_number)
    now = utcnow()
    with tenant_session(clinic.id, session_factory=factory) as session:
        today = [
            {
                "appointment": _appointment_json(appointment),
                "patient": _patient_json(patient),
            }
            for appointment, patient in appointments_repo.list_upcoming_with_patients(
                session, clinic_id=clinic.id, now=now, days=1
            )
        ]
        return {
            "clinic": {"name": clinic.name, "timezone": clinic.timezone},
            "patients": patients.count_patients(session, clinic_id=clinic.id),
            "upcoming_appointments_7d": appointments_repo.count_upcoming(
                session, clinic_id=clinic.id, now=now, days=7
            ),
            "pending_reminders": reminders.count_pending(session, clinic_id=clinic.id),
            "unmatched_7d": unmatched_messages.count_since(
                session, clinic_id=clinic.id, since=now - timedelta(days=7)
            ),
            "today": today,
        }


@router.get("/patients", dependencies=[Depends(require_internal_token)])
def list_patients_endpoint(
    clinic_whatsapp_number: str,
    q: str | None = None,
    factory=Depends(get_db_factory),
) -> list[dict]:
    clinic = _resolve_clinic(factory, clinic_whatsapp_number)
    now = utcnow()
    with tenant_session(clinic.id, session_factory=factory) as session:
        result = []
        for patient in patients.list_patients(session, clinic_id=clinic.id, q=q):
            upcoming = appointments_repo.get_upcoming_for_patient(
                session, clinic_id=clinic.id, patient_id=patient.id, now=now
            )
            entry = _patient_json(patient)
            entry["upcoming_appointment"] = (
                _appointment_json(upcoming) if upcoming else None
            )
            result.append(entry)
        return result


@router.get("/patients/{patient_id}", dependencies=[Depends(require_internal_token)])
def patient_detail(
    patient_id: str,
    clinic_whatsapp_number: str,
    factory=Depends(get_db_factory),
) -> dict:
    clinic = _resolve_clinic(factory, clinic_whatsapp_number)
    try:
        pid = uuid_mod.UUID(patient_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown patient")
    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = patients.get_patient(session, clinic_id=clinic.id, patient_id=pid)
        if patient is None:
            raise HTTPException(status_code=404, detail="Unknown patient")
        return {
            "patient": _patient_json(patient),
            "has_service_consent": consents.has_active_consent(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                consent_type="service",
            ),
            "appointments": [
                _appointment_json(a)
                for a in appointments_repo.list_for_patient(
                    session, clinic_id=clinic.id, patient_id=patient.id
                )
            ],
            "regimens": [
                {
                    "id": str(r.id),
                    "medicine_name": r.medicine_name,
                    "dose": r.dose,
                    "times": r.times,
                    "start_date": str(r.start_date),
                    "end_date": str(r.end_date) if r.end_date else None,
                    "note": r.note,
                    "entered_by": r.entered_by,
                }
                for r in regimens.list_for_patient(
                    session, clinic_id=clinic.id, patient_id=patient.id
                )
            ],
            "pending_reminders": [
                {
                    "id": str(rem.id),
                    "kind": rem.kind,
                    "send_at": _iso(rem.send_at),
                }
                for rem in reminders.list_pending_for_patient(
                    session, clinic_id=clinic.id, patient_id=patient.id
                )
            ],
        }


@router.get("/appointments", dependencies=[Depends(require_internal_token)])
def list_appointments_endpoint(
    clinic_whatsapp_number: str,
    days: int = 7,
    factory=Depends(get_db_factory),
) -> list[dict]:
    clinic = _resolve_clinic(factory, clinic_whatsapp_number)
    days = max(1, min(days, 60))
    with tenant_session(clinic.id, session_factory=factory) as session:
        return [
            {
                "appointment": _appointment_json(appointment),
                "patient": _patient_json(patient),
            }
            for appointment, patient in appointments_repo.list_upcoming_with_patients(
                session, clinic_id=clinic.id, now=utcnow(), days=days
            )
        ]


@router.get("/unmatched", dependencies=[Depends(require_internal_token)])
def list_unmatched_endpoint(
    clinic_whatsapp_number: str,
    limit: int = 50,
    factory=Depends(get_db_factory),
) -> list[dict]:
    """The review queue: what patients asked that the bot couldn't answer."""
    clinic = _resolve_clinic(factory, clinic_whatsapp_number)
    with tenant_session(clinic.id, session_factory=factory) as session:
        entries = unmatched_messages.list_unmatched(
            session, clinic_id=clinic.id, limit=max(1, min(limit, 200))
        )
        by_id = {
            p.id: p
            for p in patients.list_patients(session, clinic_id=clinic.id, limit=1000)
        }
        return [
            {
                "id": str(e.id),
                "text": e.text,
                "created_at": _iso(e.created_at),
                "patient_phone": (
                    by_id[e.patient_id].phone_e164 if e.patient_id in by_id else None
                ),
            }
            for e in entries
        ]


# --- Session 9: staff sends (message / report) --------------------------------


class StaffMessage(BaseModel):
    clinic_whatsapp_number: str
    patient_phone: str
    text: str = Field(min_length=1, max_length=1500)


def _sendable_patient(session, clinic, patient_phone: str):
    """Resolve patient + enforce the consent gate every outbound send obeys."""
    patient = patients.get_patient_by_phone(
        session, clinic_id=clinic.id, phone_e164=patient_phone
    )
    if patient is None:
        raise HTTPException(status_code=404, detail="Unknown patient phone")
    if not consents.has_active_consent(
        session, clinic_id=clinic.id, patient_id=patient.id, consent_type="service"
    ):
        raise HTTPException(
            status_code=409, detail="Patient has no active service consent"
        )
    return patient


@router.post("/messages", dependencies=[Depends(require_internal_token)])
def send_staff_message(
    body: StaffMessage,
    factory=Depends(get_db_factory),
    channel=Depends(get_messaging_channel),
) -> dict:
    """Free-text staff → patient send (reception replies, report-ready pings).

    WhatsApp constraint worth knowing: freeform messages only deliver inside
    the 24h window after the patient's last message; outside it, providers
    require pre-approved templates (a later session).
    """
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number)
    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = _sendable_patient(session, clinic, body.patient_phone)
        sid = channel.send(OutboundMessage(to=patient.phone_e164, text=body.text))
        # Ids only — staff message bodies stay out of the audit log, same
        # rule as patient bodies.
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="staff_message_sent",
            payload={"message_sid": sid, "length": len(body.text)},
        )
        return {"message_sid": sid}


@router.post("/reports", dependencies=[Depends(require_internal_token)])
async def send_report(
    clinic_whatsapp_number: str = Form(...),
    patient_phone: str = Form(...),
    caption: str = Form(""),
    file: UploadFile = File(...),
    factory=Depends(get_db_factory),
    channel=Depends(get_messaging_channel),
) -> dict:
    """Upload a report file and send it to the patient on WhatsApp.

    The file is stored under media/ with an unguessable name and served via
    PUBLIC_BASE_URL/media/… so the provider can fetch it. The filename the
    staff uploaded is treated as PHI: it is not stored, logged, or audited.
    """
    clinic = _resolve_clinic(factory, clinic_whatsapp_number)
    extension = Path(file.filename or "").suffix.lower()
    if extension not in ALLOWED_REPORT_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"Allowed file types: {', '.join(sorted(ALLOWED_REPORT_EXTENSIONS))}",
        )
    data = await file.read()
    if len(data) > MAX_REPORT_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 10 MB)")
    if not settings.public_base_url:
        raise HTTPException(
            status_code=409,
            detail="PUBLIC_BASE_URL must be set so WhatsApp can fetch the file",
        )

    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = _sendable_patient(session, clinic, patient_phone)

        stored_name = f"{uuid_mod.uuid4().hex}{extension}"
        MEDIA_DIR.mkdir(exist_ok=True)
        (MEDIA_DIR / stored_name).write_bytes(data)
        url = f"{settings.public_base_url.rstrip('/')}/media/{stored_name}"

        text = caption.strip() or f"Your report from {clinic.name} is attached."
        sid = channel.send(
            OutboundMessage(to=patient.phone_e164, text=text, media_urls=[url])
        )
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="report_sent",
            payload={"message_sid": sid, "stored_name": stored_name},
        )
        return {"message_sid": sid, "stored_name": stored_name}
