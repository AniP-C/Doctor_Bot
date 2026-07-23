"""Menu item 4: the patient's own medicine list.

Read-only: lists the patient's ACTIVE medicine regimens (name, dose, dosing
times) so a patient can check what they've been prescribed and when to take it.
Same "active" rule as the staff dashboard (open-ended, or not past end_date in
the clinic's timezone). Content is operator-entered and shown verbatim — never
AI-generated (master plan guardrail).
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.models import Clinic, Patient
from app.repositories import regimens

EMPTY_TEXT = "You have no active medicine reminders right now. 💊"


def _fmt_hhmm(hhmm: str) -> str:
    """'21:00' → '9:00pm' (dosing times are stored 24h clinic-local)."""
    hour, minute = int(hhmm[:2]), int(hhmm[3:5])
    suffix = "am" if hour < 12 else "pm"
    return f"{hour % 12 or 12}:{minute:02d}{suffix}"


def show(session: Session, clinic: Clinic, patient: Patient) -> str:
    today_local = datetime.now(ZoneInfo(clinic.timezone)).date()
    active = [
        r
        for r in regimens.list_for_patient(
            session, clinic_id=clinic.id, patient_id=patient.id
        )
        if r.end_date is None or r.end_date >= today_local
    ]
    if not active:
        return EMPTY_TEXT
    lines = [f"Your current medicine reminders from {clinic.name}:", ""]
    for regimen in active:
        name = regimen.medicine_name + (f" — {regimen.dose}" if regimen.dose else "")
        times = ", ".join(_fmt_hhmm(t) for t in regimen.times)
        lines.append(f"• {name}")
        lines.append(f"  ⏰ {times}")
        if regimen.note:
            lines.append(f"  {regimen.note}")
    return "\n".join(lines)
