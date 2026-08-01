"""Internal (clinic-staff-facing) HTTP API — Session 8 onward.

Auth (multi-clinic pass): two kinds of bearer token.
  - The shared INTERNAL_API_TOKEN is the ADMIN token — it sees every clinic
    (the dashboard keeps its clinic picker).
  - Each clinic may also have its own `dashboard_token` — a login with it is
    SCOPED to that one clinic; any request naming a different clinic gets 403.
Tokens are compared constant-time (admin) / by unique-index lookup (clinic).
The API stays fail-closed: 503 only when nothing is configured at all (no admin
token AND no clinic token exists); a bad token against a configured API is 401.
A real per-user staff-auth story (accounts, roles) is still a later phase.

These endpoints are for receptionists/operators, never patients — patient
interaction happens only over WhatsApp.
"""
import re
import secrets
import uuid as uuid_mod
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator

from app.channels.base import ChannelSendError, OutboundMessage
from app.channels.factory import get_channel, get_channel_for_clinic
from app.config import settings
from app.db import get_session_factory, tenant_session
from app.repositories import (
    adherence,
    audit,
    clinic_profiles,
    clinics,
    consents,
    follow_ups as follow_ups_repo,
    instruction_hints,
    patients,
    pending_reports,
    prescriptions as prescriptions_repo,
    reception,
    regimens,
    reminders,
    review_requests,
    unmatched_messages,
)
from app.repositories import appointments as appointments_repo
from app.repositories.patients import PhoneInUse
from app.scheduling import reviews as reviews_flow
from app.scheduling.medicine import schedule_regimen_reminders
from app.timeutil import ensure_utc, reply_window_closes_at, reply_window_open, utcnow

router = APIRouter(prefix="/internal", tags=["internal"])

_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Staff-uploaded report files, served under /media with unguessable names so
# WhatsApp (Meta) can fetch them by public link when a file is actually sent.
# Real object storage is a deployment concern, not a POC one.
MEDIA_DIR = Path("media")
ALLOWED_REPORT_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}
MAX_REPORT_BYTES = 10 * 1024 * 1024  # under WhatsApp's caps (docs 100 MB, images 5 MB)


def get_db_factory():
    """Session factory as a dependency so tests can override it."""
    return get_session_factory()


def get_messaging_channel():
    """Channel as a dependency so tests can substitute a FakeChannel."""
    return get_channel()


@dataclass
class AuthContext:
    """Who is calling: an admin (all clinics) or a single scoped clinic."""
    role: str                      # "admin" | "clinic"
    clinic_id: uuid_mod.UUID | None  # None for admin; the one clinic otherwise


def require_internal_token(
    authorization: str = Header(default=""),
    factory=Depends(get_db_factory),
) -> AuthContext:
    provided = authorization.removeprefix("Bearer ").strip()
    admin_token = settings.internal_api_token
    # Admin (shared) token first — no DB hit, constant-time compare.
    if admin_token and provided and secrets.compare_digest(provided, admin_token):
        return AuthContext(role="admin", clinic_id=None)
    # Otherwise a per-clinic token, scoped to that clinic.
    with factory() as session:
        clinic = (
            clinics.get_clinic_by_dashboard_token(session, provided)
            if provided
            else None
        )
        configured = bool(admin_token) or clinics.has_any_dashboard_token(session)
    if clinic is not None:
        return AuthContext(role="clinic", clinic_id=clinic.id)
    if not configured:
        # Nothing to authenticate against — fail closed and signal misconfig.
        raise HTTPException(status_code=503, detail="Internal API not configured")
    raise HTTPException(status_code=401, detail="Invalid internal token")


def _resolve_clinic(factory, whatsapp_number: str, auth: AuthContext):
    """Resolve the target clinic AND enforce token scope: a clinic-scoped token
    may only ever touch its own clinic (403 otherwise). Admin tokens pass."""
    with factory() as session:
        clinic = clinics.get_clinic_by_whatsapp_number(session, whatsapp_number)
    if clinic is None:
        raise HTTPException(status_code=404, detail="Unknown clinic number")
    if auth.role == "clinic" and clinic.id != auth.clinic_id:
        raise HTTPException(
            status_code=403, detail="Not authorized for this clinic"
        )
    return clinic


def _require_admin(auth: AuthContext) -> None:
    """Onboarding/removing clinics and minting their tokens is an ADMIN-only
    action — a clinic-scoped token must never be able to create another
    clinic, deactivate itself/others, or rotate its own token (that would let
    a compromised clinic token lock out the real operator)."""
    if auth.role != "admin":
        raise HTTPException(
            status_code=403, detail="Admin token required for clinic management"
        )


def _get_clinic_or_404(session, clinic_id_str: str):
    try:
        cid = uuid_mod.UUID(clinic_id_str)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown clinic")
    clinic = clinics.get_clinic(session, cid)
    if clinic is None:
        raise HTTPException(status_code=404, detail="Unknown clinic")
    return clinic


def _clinic_admin_json(clinic) -> dict:
    return {
        "id": str(clinic.id),
        "name": clinic.name,
        "whatsapp_number": clinic.whatsapp_number,
        "timezone": clinic.timezone,
        "is_active": clinic.is_active,
        "has_token": clinic.dashboard_token is not None,
        # phone_number_id is not a secret (it's in every webhook payload), so
        # it's safe to surface for the admin UI. The access TOKEN is a secret
        # and is NEVER returned — only a boolean that it's set.
        "meta_phone_number_id": clinic.meta_phone_number_id,
        "has_whatsapp_config": bool(
            clinic.meta_phone_number_id or clinic.meta_access_token
        ),
        # App secret + verify token are secrets — expose only "is it set".
        "has_app_secret": clinic.meta_app_secret is not None,
        "has_verify_token": clinic.meta_verify_token is not None,
    }


# --- Session 8: medicine regimens ---------------------------------------------


class RegimenCreate(BaseModel):
    clinic_whatsapp_number: str
    patient_phone: str
    medicine_name: str = Field(min_length=1, max_length=128)
    # Optional since Session 9 (clinics dropped the mandatory mg field).
    dose: str | None = Field(default=None, max_length=64)
    times: list[str] = Field(min_length=1, max_length=8)
    start_date: date
    end_date: date | None = None
    # Instruction note = the selected chips joined verbatim (never AI-made).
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


@router.post("/regimens")
def create_regimen(
    body: RegimenCreate,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)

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
            dose=(body.dose or None),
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


@router.post("/regimens/{regimen_id}/end")
def end_regimen(
    regimen_id: str,
    body: RegimenEnd,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    import uuid as _uuid

    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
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


def _reply_window_json(last_inbound_at: datetime | None) -> dict:
    """Whether a free-form WhatsApp send to this patient would go through
    right now, and when that stops/started being true. Computed fresh on every
    request (never cached) so the dashboard always shows the true live state.
    Shared calc lives in app.timeutil (also used by the reminder engine for
    the review-request send-or-hold decision)."""
    closes_at = reply_window_closes_at(last_inbound_at)
    return {
        "reply_window_open": reply_window_open(last_inbound_at),
        "reply_window_closes_at": closes_at.isoformat() if closes_at else None,
    }


def _patient_json(patient) -> dict:
    return {
        "id": str(patient.id),
        "phone": patient.phone_e164,
        "name": patient.name,
        "age": patient.age,
        "source": patient.source,
        "campaign": patient.campaign,
        "created_at": _iso(patient.created_at),
        "last_inbound_at": _iso(patient.last_inbound_at),
        "first_visited_at": _iso(patient.first_visited_at),
        "visited": patient.first_visited_at is not None,
        **_reply_window_json(patient.last_inbound_at),
    }


def _appointment_json(appointment) -> dict:
    return {
        "id": str(appointment.id),
        "slot_start": _iso(appointment.slot_start),
        "slot_end": _iso(appointment.slot_end),
        "status": appointment.status,
    }


@router.get("/whoami")
def whoami(auth: AuthContext = Depends(require_internal_token)) -> dict:
    """Tells the dashboard which kind of token it's holding, so it knows
    whether to show the clinic picker / clinic-management screen (admin) or
    lock to a single clinic (clinic-scoped) — without guessing from list
    lengths (a lone admin with exactly one clinic in the whole registry would
    otherwise look identical to a clinic-scoped login)."""
    return {"role": auth.role, "clinic_id": str(auth.clinic_id) if auth.clinic_id else None}


@router.get("/clinics")
def list_clinics_endpoint(
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> list[dict]:
    """The registry — feeds the dashboard's clinic picker and (for admins)
    the clinic-management screen. Admin tokens see every clinic, active or
    not; a clinic-scoped token sees only its own (so the dashboard naturally
    hides the picker and can't switch tenants)."""
    with factory() as session:
        registry = clinics.list_clinics(session)
        if auth.role == "clinic":
            registry = [c for c in registry if c.id == auth.clinic_id]
        return [_clinic_admin_json(clinic) for clinic in registry]


_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def _clean_optional(value: str | None) -> str | None:
    """'' / whitespace / None → None; otherwise the stripped string."""
    if value is None:
        return None
    return value.strip() or None


class ClinicCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    whatsapp_number: str = Field(min_length=3, max_length=32)
    timezone: str = Field(default="Asia/Kolkata", max_length=64)
    # Per-clinic WhatsApp (optional): leave blank to use the shared default
    # number from .env. When set, this clinic sends from its own number.
    meta_phone_number_id: str | None = Field(default=None, max_length=64)
    meta_access_token: str | None = Field(default=None, max_length=1024)
    # For a clinic on its OWN Meta app (optional): its App Secret verifies that
    # clinic's inbound webhooks; verify token is its GET-handshake token (a
    # clinic can reuse the global verify token instead of setting one).
    meta_app_secret: str | None = Field(default=None, max_length=256)
    meta_verify_token: str | None = Field(default=None, max_length=128)
    # Location (optional): patient-facing, shown when they ask for directions.
    address: str | None = Field(default=None, max_length=1000)
    maps_url: str | None = Field(default=None, max_length=500)

    @field_validator("whatsapp_number")
    @classmethod
    def _e164(cls, value: str) -> str:
        # Strict E.164 (no spaces/dashes): a malformed number here fails
        # SILENTLY at runtime — inbound webhook matching is an exact string
        # compare against Meta's payload, so a stray space means this
        # clinic's WhatsApp bot never receives a message and nothing ever
        # logs an error about it. Reject bad input at entry instead.
        cleaned = value.strip()
        if not _E164_RE.match(cleaned):
            raise ValueError(
                f"whatsapp_number must be E.164 (e.g. +14155238886, no spaces), got {value!r}"
            )
        return cleaned


@router.post("/clinics")
def create_clinic_endpoint(
    body: ClinicCreate,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Onboard a new clinic and auto-generate its dashboard token in one step
    — no more dropping to scripts/create_clinic.py + scripts/set_clinic_token.py
    by hand. The token is returned ONCE; it is never shown again (same
    discipline as the CLI script).

    Optionally captures the clinic's own WhatsApp credentials (so it sends from
    its own number) and its location (address + Google Maps link) right at
    onboarding — all optional, each backward-compatible with the shared setup.
    """
    _require_admin(auth)
    number = body.whatsapp_number.strip()
    phone_number_id = _clean_optional(body.meta_phone_number_id)
    access_token = _clean_optional(body.meta_access_token)
    app_secret = _clean_optional(body.meta_app_secret)
    verify_token = _clean_optional(body.meta_verify_token)
    address = _clean_optional(body.address)
    maps_url = _clean_optional(body.maps_url)
    with factory() as session:
        if clinics.get_clinic_by_whatsapp_number(session, number) is not None:
            raise HTTPException(
                status_code=409, detail="A clinic with that WhatsApp number already exists"
            )
        clinic = clinics.create_clinic(
            session, name=body.name.strip(), whatsapp_number=number,
            timezone=body.timezone.strip() or "Asia/Kolkata",
        )
        token = secrets.token_urlsafe(32)
        clinics.set_dashboard_token(session, clinic, token)
        if phone_number_id or access_token or app_secret or verify_token:
            clinics.set_whatsapp_config(
                session, clinic,
                meta_phone_number_id=phone_number_id,
                meta_access_token=access_token,
                meta_app_secret=app_secret,
                meta_verify_token=verify_token,
            )
        audit.log_event(
            session, clinic_id=clinic.id, event_type="clinic_created",
            payload={"name": clinic.name, "own_whatsapp": bool(phone_number_id or access_token)},
        )
        session.commit()
        clinic_id = clinic.id
        clinic_json = _clinic_admin_json(clinic)

    # Seed the location into the clinic profile (a tenant-scoped table) so the
    # directions/timings reply can serve it. Separate tenant_session because
    # the profile is under RLS while the clinics registry is not.
    if address or maps_url:
        with tenant_session(clinic_id, session_factory=factory) as session:
            clinic_profiles.upsert_profile(
                session, clinic_id=clinic_id, address=address, maps_url=maps_url
            )

    return {"clinic": clinic_json, "dashboard_token": token}


@router.post("/clinics/{clinic_id}/deactivate")
def deactivate_clinic_endpoint(
    clinic_id: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """'Remove' a clinic. Soft delete: inbound WhatsApp messages to its number
    are dropped (identical to an unregistered number) and no reminders send,
    but every patient/appointment/audit row stays intact — reversible via
    /reactivate. A hard delete isn't offered here: it would either cascade-
    destroy real patient history and an immutable audit trail, or leave
    orphaned rows, for no operational benefit over deactivation."""
    _require_admin(auth)
    with factory() as session:
        clinic = _get_clinic_or_404(session, clinic_id)
        clinics.deactivate_clinic(session, clinic)
        audit.log_event(
            session, clinic_id=clinic.id, event_type="clinic_deactivated"
        )
        session.commit()
        return _clinic_admin_json(clinic)


@router.post("/clinics/{clinic_id}/reactivate")
def reactivate_clinic_endpoint(
    clinic_id: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    _require_admin(auth)
    with factory() as session:
        clinic = _get_clinic_or_404(session, clinic_id)
        clinics.reactivate_clinic(session, clinic)
        audit.log_event(
            session, clinic_id=clinic.id, event_type="clinic_reactivated"
        )
        session.commit()
        return _clinic_admin_json(clinic)


@router.post("/clinics/{clinic_id}/rotate-token")
def rotate_clinic_token_endpoint(
    clinic_id: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Issue a fresh dashboard token for a clinic, invalidating the old one
    immediately (e.g. it leaked, or staff turnover). Returned ONCE."""
    _require_admin(auth)
    with factory() as session:
        clinic = _get_clinic_or_404(session, clinic_id)
        token = secrets.token_urlsafe(32)
        clinics.set_dashboard_token(session, clinic, token)
        audit.log_event(
            session, clinic_id=clinic.id, event_type="clinic_token_rotated"
        )
        session.commit()
        return {"clinic": _clinic_admin_json(clinic), "dashboard_token": token}


class WhatsappConfig(BaseModel):
    # Every field: null = leave unchanged (so you can edit one without
    # re-pasting the secrets), "" = clear (fall back to the shared default),
    # any value = replace. phone_number_id is non-secret; the others are.
    meta_phone_number_id: str | None = Field(default=None, max_length=64)
    meta_access_token: str | None = Field(default=None, max_length=1024)
    meta_app_secret: str | None = Field(default=None, max_length=256)
    meta_verify_token: str | None = Field(default=None, max_length=128)


@router.put("/clinics/{clinic_id}/whatsapp-config")
def set_clinic_whatsapp_config_endpoint(
    clinic_id: str,
    body: WhatsappConfig,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Set/update a clinic's own WhatsApp (Meta) credentials so it sends from —
    and (for a clinic on its own Meta app) receives on — its own number.
    Admin-only. Secrets are never returned — the response only reports whether
    each is present."""
    _require_admin(auth)
    with factory() as session:
        clinic = _get_clinic_or_404(session, clinic_id)
        clinics.set_whatsapp_config(
            session, clinic,
            meta_phone_number_id=body.meta_phone_number_id,
            meta_access_token=body.meta_access_token,
            meta_app_secret=body.meta_app_secret,
            meta_verify_token=body.meta_verify_token,
        )
        audit.log_event(
            session, clinic_id=clinic.id, event_type="clinic_whatsapp_config_set",
            payload={"has_config": bool(clinic.meta_phone_number_id or clinic.meta_access_token)},
        )
        session.commit()
        return _clinic_admin_json(clinic)


@router.get("/overview")
def overview(
    clinic_whatsapp_number: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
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


@router.get("/patients")
def list_patients_endpoint(
    clinic_whatsapp_number: str,
    q: str | None = None,
    view: str = "all",
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> list[dict]:
    """view="patients" narrows to actual clinic patients (visited at least
    once, or reception-added); default "all" keeps every WhatsApp contact —
    the dashboard's Patients tab asks for "patients", with a show-all toggle."""
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    now = utcnow()
    with tenant_session(clinic.id, session_factory=factory) as session:
        result = []
        for patient in patients.list_patients(
            session, clinic_id=clinic.id, q=q, visited_only=(view == "patients")
        ):
            upcoming = appointments_repo.get_upcoming_for_patient(
                session, clinic_id=clinic.id, patient_id=patient.id, now=now
            )
            entry = _patient_json(patient)
            entry["upcoming_appointment"] = (
                _appointment_json(upcoming) if upcoming else None
            )
            result.append(entry)
        return result


class PatientCreate(BaseModel):
    clinic_whatsapp_number: str
    phone_e164: str = Field(min_length=3, max_length=32)
    name: str | None = Field(default=None, max_length=255)
    age: int | None = Field(default=None, ge=0, le=130)


@router.post("/patients")
def add_patient_endpoint(
    body: PatientCreate,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Reception pre-registers a walk-in. No consent is recorded — the patient
    can't be messaged (reminders/staff sends are consent-gated) until they
    message the clinic on WhatsApp, which is what records service consent. The
    dashboard surfaces that caveat."""
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    phone = body.phone_e164.strip()
    with tenant_session(clinic.id, session_factory=factory) as session:
        if patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=phone
        ):
            raise HTTPException(
                status_code=409, detail="A patient with that phone already exists"
            )
        patient = patients.create_patient(
            session,
            clinic_id=clinic.id,
            phone_e164=phone,
            name=(body.name.strip() if body.name else None),
            source="manual",
        )
        if body.age is not None:
            patients.update_patient(session, patient, age=body.age)
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="patient_created",
            payload={"source": "manual"},
        )
        return {"patient": _patient_json(patient)}


@router.get("/patients/{patient_id}")
def patient_detail(
    patient_id: str,
    clinic_whatsapp_number: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    try:
        pid = uuid_mod.UUID(patient_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown patient")
    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = patients.get_patient(session, clinic_id=clinic.id, patient_id=pid)
        if patient is None:
            raise HTTPException(status_code=404, detail="Unknown patient")
        today_local = datetime.now(ZoneInfo(clinic.timezone)).date()
        return {
            "patient": _patient_json(patient),
            "has_service_consent": consents.has_active_consent(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                consent_type="service",
            ),
            "adherence": adherence.summary_for_patient(
                session, clinic_id=clinic.id, patient_id=patient.id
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
                    # Active = open-ended or not yet past its end date.
                    "status": (
                        "active"
                        if (r.end_date is None or r.end_date >= today_local)
                        else "past"
                    ),
                }
                for r in regimens.list_for_patient(
                    session, clinic_id=clinic.id, patient_id=patient.id
                )
            ],
            "prescriptions": [
                {
                    "id": str(p.id),
                    "text": p.text,
                    "has_attachment": p.attachment_path is not None,
                    "entered_by": p.entered_by,
                    "created_at": _iso(p.created_at),
                }
                for p in prescriptions_repo.list_for_patient(
                    session, clinic_id=clinic.id, patient_id=patient.id
                )
            ],
            "follow_ups": [
                {
                    "id": str(f.id),
                    "due_date": str(f.due_date) if f.due_date else None,
                    "note": f.note,
                    "status": f.status,
                    "entered_by": f.entered_by,
                    "created_at": _iso(f.created_at),
                }
                for f in follow_ups_repo.list_for_patient(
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


@router.get("/appointments")
def list_appointments_endpoint(
    clinic_whatsapp_number: str,
    days: int = 7,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> list[dict]:
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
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


class AppointmentComplete(BaseModel):
    clinic_whatsapp_number: str


@router.post("/appointments/{appointment_id}/complete")
def complete_appointment_endpoint(
    appointment_id: str,
    body: AppointmentComplete,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Mark a booked appointment as visited/attended. It leaves the upcoming
    schedule (which lists only active statuses); the patient stays in the
    always-complete patients list. Also schedules the two-step Google Review
    ask (app.scheduling.reviews) REVIEW_REQUEST_DELAY_HOURS from now."""
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    try:
        aid = uuid_mod.UUID(appointment_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown appointment")
    with tenant_session(clinic.id, session_factory=factory) as session:
        appointment = appointments_repo.get_appointment(
            session, clinic_id=clinic.id, appointment_id=aid
        )
        if appointment is None:
            raise HTTPException(status_code=404, detail="Unknown appointment")
        appointments_repo.complete_appointment(session, appointment)
        # First visit promotes them from WhatsApp contact to actual patient —
        # this is what moves them onto the dashboard's Patients tab.
        visited_patient = patients.get_patient(
            session, clinic_id=clinic.id, patient_id=appointment.patient_id
        )
        if visited_patient is not None:
            patients.mark_visited(session, visited_patient, when=utcnow())
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=appointment.patient_id,
            event_type="appointment_completed",
            payload={"appointment_id": str(appointment.id)},
        )
        review_requests.create(
            session,
            clinic_id=clinic.id,
            patient_id=appointment.patient_id,
            appointment_id=appointment.id,
        )
        reminders.schedule_reminder(
            session,
            clinic_id=clinic.id,
            patient_id=appointment.patient_id,
            kind="review_request",
            payload={},
            send_at=utcnow() + timedelta(hours=settings.review_request_delay_hours),
            ref_id=appointment.id,
        )
        return {"appointment": _appointment_json(appointment)}


@router.get("/review-requests")
def list_review_requests_endpoint(
    clinic_whatsapp_number: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> list[dict]:
    """Google-review asks that couldn't auto-send (the 24h window was closed
    at the 3h mark) — staff can trigger them by hand once the patient
    messages again, or skip."""
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        by_id = {
            p.id: p
            for p in patients.list_patients(session, clinic_id=clinic.id, limit=1000)
        }
        result = []
        for r in review_requests.list_awaiting_staff(session, clinic_id=clinic.id):
            owner = by_id.get(r.patient_id)
            result.append({
                "id": str(r.id),
                "created_at": _iso(r.created_at),
                "patient_id": str(r.patient_id),
                "patient_name": owner.name if owner else None,
                "patient_phone": owner.phone_e164 if owner else None,
                **_reply_window_json(owner.last_inbound_at if owner else None),
            })
        return result


class ReviewRequestAction(BaseModel):
    clinic_whatsapp_number: str


@router.post("/review-requests/{request_id}/send")
def send_review_request_endpoint(
    request_id: str,
    body: ReviewRequestAction,
    factory=Depends(get_db_factory),
    channel=Depends(get_messaging_channel),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Manually trigger step 1 now. If the window is STILL closed this fails
    with the same clear 422 every other send does — staff just try again once
    the patient has messaged."""
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    try:
        rid = uuid_mod.UUID(request_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown review request")
    with tenant_session(clinic.id, session_factory=factory) as session:
        review = review_requests.get(session, clinic_id=clinic.id, request_id=rid)
        if review is None:
            raise HTTPException(status_code=404, detail="Unknown review request")
        patient = patients.get_patient(session, clinic_id=clinic.id, patient_id=review.patient_id)
        if patient is None:
            raise HTTPException(status_code=404, detail="Unknown patient")
        send_channel = get_channel_for_clinic(clinic, fallback=channel)
        sid = _send_or_error(
            send_channel,
            OutboundMessage(
                to=patient.phone_e164,
                text=reviews_flow.STEP1_TEXT,
                options=reviews_flow.step1_options(),
            ),
        )
        review_requests.mark_step1_sent(session, review, when=utcnow())
        audit.log_event(
            session, clinic_id=clinic.id, patient_id=patient.id,
            event_type="reminder_sent",
            payload={"kind": "review_request", "message_sid": sid, "manual": True},
        )
        return {"id": str(review.id), "status": review.status}


@router.post("/review-requests/{request_id}/skip")
def skip_review_request_endpoint(
    request_id: str,
    body: ReviewRequestAction,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    try:
        rid = uuid_mod.UUID(request_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown review request")
    with tenant_session(clinic.id, session_factory=factory) as session:
        review = review_requests.get(session, clinic_id=clinic.id, request_id=rid)
        if review is None:
            raise HTTPException(status_code=404, detail="Unknown review request")
        review_requests.mark_skipped(session, review)
        return {"id": str(review.id), "status": review.status}


@router.get("/reception")
def list_reception_endpoint(
    clinic_whatsapp_number: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> list[dict]:
    """Open 'Talk to reception' requests — the staff inbox for patient messages
    the bot handed off."""
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        by_id = {
            p.id: p
            for p in patients.list_patients(session, clinic_id=clinic.id, limit=1000)
        }
        result = []
        for r in reception.list_open(session, clinic_id=clinic.id):
            owner = by_id.get(r.patient_id)
            result.append({
                "id": str(r.id),
                "text": r.text,
                "created_at": _iso(r.created_at),
                "patient_phone": owner.phone_e164 if owner else None,
                "patient_name": owner.name if owner else None,
                **_reply_window_json(owner.last_inbound_at if owner else None),
            })
        return result


class ReceptionResolve(BaseModel):
    clinic_whatsapp_number: str


@router.post("/reception/{request_id}/resolve")
def resolve_reception_endpoint(
    request_id: str,
    body: ReceptionResolve,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    try:
        rid = uuid_mod.UUID(request_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown reception request")
    with tenant_session(clinic.id, session_factory=factory) as session:
        request = reception.get(session, clinic_id=clinic.id, request_id=rid)
        if request is None:
            raise HTTPException(status_code=404, detail="Unknown reception request")
        reception.mark_handled(session, request)
        return {"id": str(request.id), "status": request.status}


@router.get("/unmatched")
def list_unmatched_endpoint(
    clinic_whatsapp_number: str,
    limit: int = 50,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> list[dict]:
    """The review queue: what patients asked that the bot couldn't answer."""
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        entries = unmatched_messages.list_unmatched(
            session, clinic_id=clinic.id, limit=max(1, min(limit, 200))
        )
        by_id = {
            p.id: p
            for p in patients.list_patients(session, clinic_id=clinic.id, limit=1000)
        }
        result = []
        for e in entries:
            owner = by_id.get(e.patient_id)
            result.append({
                "id": str(e.id),
                "text": e.text,
                "created_at": _iso(e.created_at),
                "patient_phone": owner.phone_e164 if owner else None,
                **_reply_window_json(owner.last_inbound_at if owner else None),
            })
        return result


class UnmatchedResolve(BaseModel):
    clinic_whatsapp_number: str


@router.post("/unmatched/{entry_id}/resolve")
def resolve_unmatched_endpoint(
    entry_id: str,
    body: UnmatchedResolve,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Mark a review-queue entry handled — the counterpart to reception's
    /resolve, so both inboxes behave the same way once staff deal with them."""
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    try:
        eid = uuid_mod.UUID(entry_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown entry")
    with tenant_session(clinic.id, session_factory=factory) as session:
        entry = unmatched_messages.get(session, clinic_id=clinic.id, entry_id=eid)
        if entry is None:
            raise HTTPException(status_code=404, detail="Unknown entry")
        unmatched_messages.mark_handled(session, entry)
        return {"id": str(entry.id), "status": entry.status}


@router.get("/inbox-counts")
def inbox_counts(
    clinic_whatsapp_number: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Lightweight counts for the sidebar badges (Reception / Unanswered
    questions) so staff see at a glance whether anything needs attention,
    without navigating into either page."""
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        return {
            "reception_open": len(reception.list_open(session, clinic_id=clinic.id)),
            "unmatched_open": unmatched_messages.count_open(session, clinic_id=clinic.id),
        }


# --- Session 9: staff sends (message / report) --------------------------------


class StaffMessage(BaseModel):
    clinic_whatsapp_number: str
    patient_phone: str
    text: str = Field(min_length=1, max_length=1500)


def _send_or_error(channel, message: OutboundMessage) -> str:
    """Send via the channel, converting a provider send failure into a clean
    502 the dashboard can display — never a bare 500 stack trace.

    The 24h-window case gets a specific, actionable message so staff know the
    send was refused by WhatsApp policy (not a bug) and needs a template.
    """
    try:
        return channel.send(message)
    except ChannelSendError as exc:
        if exc.needs_template:
            raise HTTPException(
                status_code=422,
                detail=(
                    "WhatsApp declined this message: the patient is outside the "
                    "24-hour reply window, so free-text can't be delivered. Send "
                    "an approved message template, or wait until the patient "
                    "messages the clinic again."
                ),
            ) from exc
        raise HTTPException(
            status_code=502,
            detail=f"WhatsApp could not deliver the message: {exc}",
        ) from exc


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


def _resolve_patient_by_id(session, clinic, patient_id: str):
    try:
        pid = uuid_mod.UUID(patient_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Unknown patient")
    patient = patients.get_patient(session, clinic_id=clinic.id, patient_id=pid)
    if patient is None:
        raise HTTPException(status_code=404, detail="Unknown patient")
    return patient


async def _store_optional_upload(file: UploadFile | None) -> str | None:
    """Validate + store an optional upload under media/ with an unguessable
    UUID name; return the stored name, or None when no file was sent. The
    uploaded filename is PHI — never stored, logged, or echoed."""
    if file is None or not file.filename:
        return None
    extension = Path(file.filename).suffix.lower()
    if extension not in ALLOWED_REPORT_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"Allowed file types: {', '.join(sorted(ALLOWED_REPORT_EXTENSIONS))}",
        )
    data = await file.read()
    if len(data) > MAX_REPORT_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 10 MB)")
    stored_name = f"{uuid_mod.uuid4().hex}{extension}"
    MEDIA_DIR.mkdir(exist_ok=True)
    (MEDIA_DIR / stored_name).write_bytes(data)
    return stored_name


@router.post("/messages")
def send_staff_message(
    body: StaffMessage,
    factory=Depends(get_db_factory),
    channel=Depends(get_messaging_channel),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Free-text staff → patient send (reception replies, report-ready pings).

    WhatsApp constraint worth knowing: freeform messages only deliver inside
    the 24h window after the patient's last message; outside it, providers
    require pre-approved templates (a later session).
    """
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    channel = get_channel_for_clinic(clinic, fallback=channel)
    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = _sendable_patient(session, clinic, body.patient_phone)
        sid = _send_or_error(channel, OutboundMessage(to=patient.phone_e164, text=body.text))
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


REPORT_READY_TEXT = (
    "Your report from {clinic} is ready. Please visit or contact the clinic "
    "to collect it. (For your privacy, reports aren't sent over WhatsApp.)"
)
REPORT_FILE_CAPTION = (
    "Your report from {clinic} is attached. Please contact the clinic if you "
    "have any questions."
)


@router.post("/reports")
async def notify_report_ready(
    clinic_whatsapp_number: str = Form(...),
    patient_phone: str = Form(...),
    send_file: bool = Form(False),
    file: UploadFile | None = File(default=None),
    factory=Depends(get_db_factory),
    channel=Depends(get_messaging_channel),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Report-ready notification, with an OPT-IN to attach the file.

    Default (send_file=false) is the privacy-safe DOORBELL: WhatsApp only says
    "your report is ready, please collect it"; the uploaded file is stored
    privately under media/ and never leaves the clinic. This keeps clinical
    PHI out of the chat by default (master plan §2, guardrail #1).

    When staff explicitly set send_file=true AND attach a file, the document is
    delivered over WhatsApp as an attachment. This is an informed, per-send
    override — clinical content then does travel in WhatsApp, so it's gated
    behind the flag and a real file. The uploaded filename is itself PHI and is
    never stored, logged, or echoed (an unguessable UUID name is used instead).

    24h-window-closed case: neither the doorbell text nor a direct attach can
    deliver (WhatsApp refuses free-form sends outside the window). Instead we
    send the approved `report_template_name` template with a "Send Report
    Here" quick-reply button, and remember the upload (if any) in
    pending_report_deliveries; app.handlers.router delivers it the moment the
    patient's tap reopens the window.
    """
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    channel = get_channel_for_clinic(clinic, fallback=channel)
    stored_name = await _store_optional_upload(file)
    attach = send_file and stored_name is not None
    if send_file and stored_name is None:
        raise HTTPException(
            status_code=422, detail="send_file was set but no file was attached."
        )
    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = _sendable_patient(session, clinic, patient_phone)

        if not _reply_window_json(patient.last_inbound_at)["reply_window_open"]:
            pending_reports.create(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                stored_filename=stored_name,
            )
            sid = _send_or_error(
                channel,
                OutboundMessage(
                    to=patient.phone_e164,
                    text="",
                    template_name=settings.report_template_name,
                    template_language=settings.report_template_language,
                ),
            )
            audit.log_event(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                event_type="report_template_sent",
                payload={"message_sid": sid, "has_file": stored_name is not None},
            )
            return {
                "message_sid": sid,
                "stored": stored_name is not None,
                "file_sent": False,
                "via_template": True,
            }

        if attach:
            base = settings.public_base_url.rstrip("/")
            if not base:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "Cannot send the file: PUBLIC_BASE_URL is not configured, "
                        "so WhatsApp has no public URL to fetch the document from."
                    ),
                )
            message = OutboundMessage(
                to=patient.phone_e164,
                text=REPORT_FILE_CAPTION.format(clinic=clinic.name),
                media_urls=[f"{base}/media/{stored_name}"],
            )
        else:
            message = OutboundMessage(
                to=patient.phone_e164,
                text=REPORT_READY_TEXT.format(clinic=clinic.name),
            )
        sid = _send_or_error(channel, message)
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="report_ready_notified",
            payload={
                "message_sid": sid,
                "has_file": stored_name is not None,
                "file_sent": attach,
            },
        )
        return {
            "message_sid": sid,
            "stored": stored_name is not None,
            "file_sent": attach,
            "via_template": False,
        }


# --- Clinic knowledge base (dashboard editor for the patient-facing facts) ---
# What menu options 2 (Timings & address) and 3 (Services) answer from, plus
# the Google review link. All fields optional — a clinic can fill in as much
# or as little as it wants. Everything here is shown to patients VERBATIM.

_PROFILE_DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class ClinicProfileUpdate(BaseModel):
    clinic_whatsapp_number: str
    address: str | None = Field(default=None, max_length=1000)
    maps_url: str | None = Field(default=None, max_length=500)
    google_review_url: str | None = Field(default=None, max_length=500)
    # {"mon": [["09:00","13:00"], ["17:00","20:00"]], ...} — omit/blank a day = closed.
    timings: dict[str, list[list[str]]] | None = None
    # [{"name": "Eye checkup", "description": "..."}, ...] — description optional.
    services: list[dict] | None = None

    @field_validator("address", "maps_url", "google_review_url")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("timings")
    @classmethod
    def _valid_timings(cls, value):
        if value is None:
            return None
        cleaned: dict[str, list[list[str]]] = {}
        for day, ranges in value.items():
            if day not in _PROFILE_DAY_KEYS:
                raise ValueError(f"unknown day {day!r} (use {list(_PROFILE_DAY_KEYS)})")
            for pair in ranges:
                if len(pair) != 2 or not all(_HHMM_RE.match(t) for t in pair):
                    raise ValueError(f"{day}: each time range must be [\"HH:MM\", \"HH:MM\"] (24h)")
                if pair[0] >= pair[1]:
                    raise ValueError(f"{day}: opening time must be before closing time")
            if ranges:  # drop empty days — closed is represented by absence
                cleaned[day] = ranges
        return cleaned or None

    @field_validator("services")
    @classmethod
    def _valid_services(cls, value):
        if value is None:
            return None
        cleaned = []
        for service in value:
            name = str(service.get("name", "")).strip()
            if not name:
                continue  # skip blank rows the editor may submit
            item = {"name": name}
            description = str(service.get("description", "")).strip()
            if description:
                item["description"] = description
            cleaned.append(item)
        return cleaned or None


@router.get("/clinic-profile")
def get_clinic_profile(
    clinic_whatsapp_number: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        p = clinic_profiles.get_profile(session, clinic_id=clinic.id)
        return {
            "address": p.address if p else None,
            "maps_url": p.maps_url if p else None,
            "timings": p.timings if p else None,
            "services": p.services if p else None,
            "google_review_url": p.google_review_url if p else None,
        }


@router.put("/clinic-profile")
def save_clinic_profile(
    body: ClinicProfileUpdate,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Full-form save of the clinic knowledge base. Every field is optional;
    a field cleared in the form is cleared in the DB."""
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        clinic_profiles.save_profile(
            session,
            clinic_id=clinic.id,
            address=body.address,
            timings=body.timings,
            services=body.services,
            google_review_url=body.google_review_url,
            maps_url=body.maps_url,
        )
        audit.log_event(
            session,
            clinic_id=clinic.id,
            event_type="clinic_profile_updated",
            payload={
                "has_address": body.address is not None,
                "has_maps_url": body.maps_url is not None,
                "has_timings": body.timings is not None,
                "has_services": body.services is not None,
                "has_review_url": body.google_review_url is not None,
            },
        )
        return {"ok": True}


# --- Session 9: instruction chips ---------------------------------------------


class InstructionHintCreate(BaseModel):
    clinic_whatsapp_number: str
    text: str = Field(min_length=1, max_length=120)


@router.get("/instruction-hints")
def list_instruction_hints(
    clinic_whatsapp_number: str,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> list[str]:
    """The clinic's saved custom instruction chips (presets live in the UI)."""
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        return [
            h.text for h in instruction_hints.list_hints(session, clinic_id=clinic.id)
        ]


@router.post("/instruction-hints")
def add_instruction_hint(
    body: InstructionHintCreate,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        hint = instruction_hints.add_hint(session, clinic_id=clinic.id, text=body.text)
        return {"text": hint.text}


# --- Session 9: patient basic-info edit + history records ----------------------


class PatientUpdate(BaseModel):
    clinic_whatsapp_number: str
    name: str | None = Field(default=None, max_length=255)
    age: int | None = Field(default=None, ge=0, le=130)
    phone_e164: str | None = Field(default=None, max_length=32)


@router.patch("/patients/{patient_id}")
def update_patient_endpoint(
    patient_id: str,
    body: PatientUpdate,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = _resolve_patient_by_id(session, clinic, patient_id)
        try:
            patients.update_patient(
                session,
                patient,
                name=body.name,
                age=body.age,
                phone_e164=body.phone_e164,
            )
        except PhoneInUse:
            raise HTTPException(
                status_code=409, detail="Another patient already has that phone number"
            )
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="patient_updated",
            payload={"fields": [k for k in ("name", "age", "phone_e164")
                                 if getattr(body, k) is not None]},
        )
        return {"patient": _patient_json(patient)}


@router.post("/patients/{patient_id}/prescriptions")
async def add_prescription(
    patient_id: str,
    clinic_whatsapp_number: str = Form(...),
    text: str = Form(...),
    entered_by: str = Form(...),
    file: UploadFile | None = File(default=None),
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Manual prescription entry (structured, no OCR). Attachment optional —
    a prescription saves fine with none. Nothing is sent to the patient here;
    formal signed-PDF delivery is a separate flow."""
    text = text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Prescription text is required")
    clinic = _resolve_clinic(factory, clinic_whatsapp_number, auth)
    stored_name = await _store_optional_upload(file)
    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = _resolve_patient_by_id(session, clinic, patient_id)
        prescription = prescriptions_repo.create_prescription(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            text=text,
            entered_by=entered_by.strip() or "dashboard",
            attachment_path=stored_name,
        )
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="prescription_added",
            payload={"prescription_id": str(prescription.id),
                     "has_attachment": stored_name is not None},
        )
        return {"prescription_id": str(prescription.id)}


class FollowUpCreate(BaseModel):
    clinic_whatsapp_number: str
    entered_by: str = Field(min_length=1, max_length=64)
    due_date: date | None = None
    note: str | None = Field(default=None, max_length=500)


@router.post("/patients/{patient_id}/follow-ups")
def add_follow_up(
    patient_id: str,
    body: FollowUpCreate,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Record a follow-up (due date and/or note, both optional). Clinic-side
    record only — it doesn't message the patient."""
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        patient = _resolve_patient_by_id(session, clinic, patient_id)
        follow_up = follow_ups_repo.create_follow_up(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            entered_by=body.entered_by,
            due_date=body.due_date,
            note=(body.note.strip() if body.note else None),
        )
        return {"follow_up_id": str(follow_up.id)}


class FollowUpResolve(BaseModel):
    clinic_whatsapp_number: str


@router.post("/patients/{patient_id}/follow-ups/{follow_up_id}/done")
def mark_follow_up_done(
    patient_id: str,
    follow_up_id: str,
    body: FollowUpResolve,
    factory=Depends(get_db_factory),
    auth: AuthContext = Depends(require_internal_token),
) -> dict:
    """Close out a follow-up once staff have acted on it — without this, a
    follow-up had no way to ever leave the 'pending' state on the dashboard."""
    clinic = _resolve_clinic(factory, body.clinic_whatsapp_number, auth)
    with tenant_session(clinic.id, session_factory=factory) as session:
        _resolve_patient_by_id(session, clinic, patient_id)  # 404s a bad patient id
        try:
            fid = uuid_mod.UUID(follow_up_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Unknown follow-up")
        follow_up = follow_ups_repo.get(session, clinic_id=clinic.id, follow_up_id=fid)
        if follow_up is None:
            raise HTTPException(status_code=404, detail="Unknown follow-up")
        follow_ups_repo.mark_done(session, follow_up)
        return {"follow_up_id": str(follow_up.id), "status": follow_up.status}
