"""Expand a medicine regimen into concrete scheduled reminders (Session 8).

Occurrences are pre-generated at entry time (the APScheduler engine then
just sends whatever is due — it never re-derives schedules). Horizon-capped:
open-ended or very long regimens get MEDICINE_REMINDER_HORIZON_DAYS of
sends up front.
TODO (Celery upgrade): a nightly job that tops up rolling occurrences for
regimens whose horizon has moved — until then, re-POST the regimen to
extend it.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Clinic, MedicineRegimen, Patient
from app.repositories import reminders
from app.timeutil import utcnow


def _parse_hhmm(value: str):
    from datetime import time

    return time(int(value[:2]), int(value[3:5]))


def reminder_text(clinic_name: str, regimen: MedicineRegimen) -> str:
    # Name + (optional) dose + the receptionist's note VERBATIM (only if
    # provided) — never AI-inferred, per the master plan guardrails. Dose is
    # optional since Session 9; the note carries the instruction chips.
    medicine = regimen.medicine_name
    if regimen.dose:
        medicine += f" — {regimen.dose}"
    text = f"Medicine reminder from {clinic_name}: {medicine}."
    if regimen.note:
        text += f" {regimen.note}"
    return text


def schedule_regimen_reminders(
    session: Session,
    *,
    clinic: Clinic,
    patient: Patient,
    regimen: MedicineRegimen,
    now: datetime | None = None,
) -> tuple[int, bool]:
    """Create future reminder rows for the regimen.

    Returns (count scheduled, horizon_capped) — capped=True means the
    regimen runs past the pre-generation horizon and needs a later top-up.
    """
    now = now or utcnow()
    tz = ZoneInfo(clinic.timezone)
    horizon_end = regimen.start_date + timedelta(
        days=settings.medicine_reminder_horizon_days
    )
    if regimen.end_date is not None and regimen.end_date <= horizon_end:
        effective_end, capped = regimen.end_date, False
    else:  # open-ended, or ends past the horizon → pre-generate up to horizon
        effective_end, capped = horizon_end, True

    text = reminder_text(clinic.name, regimen)
    count = 0
    day = regimen.start_date
    while day <= effective_end:
        for hhmm in regimen.times:
            local = datetime.combine(day, _parse_hhmm(hhmm), tzinfo=tz)
            send_at = local.astimezone(timezone.utc)
            if send_at <= now:
                continue  # entry mid-course: past doses are not reminded
            reminders.schedule_reminder(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                kind="medicine",
                payload={"text": text, "regimen_id": str(regimen.id)},
                send_at=send_at,
                ref_id=regimen.id,
            )
            count += 1
        day += timedelta(days=1)
    return count, capped
