"""Import every model here so Base.metadata is complete wherever it's used
(Alembic autogenerate, tests, create_all). New models must be added here.
"""
from app.models.appointment import Appointment
from app.models.audit import AuditLogEntry
from app.models.base import Base
from app.models.clinic import Clinic
from app.models.clinic_profile import ClinicProfile
from app.models.consent import CONSENT_TYPES, ConsentRecord
from app.models.patient import Patient
from app.models.regimen import MedicineRegimen
from app.models.reminder import ScheduledReminder
from app.models.unmatched import UnmatchedMessage

__all__ = [
    "Appointment",
    "AuditLogEntry",
    "Base",
    "CONSENT_TYPES",
    "Clinic",
    "ClinicProfile",
    "ConsentRecord",
    "MedicineRegimen",
    "Patient",
    "ScheduledReminder",
    "UnmatchedMessage",
]
