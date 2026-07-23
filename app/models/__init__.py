"""Import every model here so Base.metadata is complete wherever it's used
(Alembic autogenerate, tests, create_all). New models must be added here.
"""
from app.models.adherence import ADHERENCE_STATUSES, AdherenceCheckin
from app.models.appointment import Appointment
from app.models.audit import AuditLogEntry
from app.models.base import Base
from app.models.clinic import Clinic
from app.models.clinic_profile import ClinicProfile
from app.models.consent import CONSENT_TYPES, ConsentRecord
from app.models.follow_up import FOLLOW_UP_STATUSES, FollowUp
from app.models.instruction_hint import ClinicInstructionHint
from app.models.patient import Patient
from app.models.pending_report import PENDING_REPORT_STATUSES, PendingReportDelivery
from app.models.prescription import Prescription
from app.models.reception import RECEPTION_STATUSES, ReceptionRequest
from app.models.regimen import MedicineRegimen
from app.models.reminder import ScheduledReminder
from app.models.review_request import REVIEW_REQUEST_STATUSES, ReviewRequest
from app.models.unmatched import UnmatchedMessage

__all__ = [
    "ADHERENCE_STATUSES",
    "AdherenceCheckin",
    "Appointment",
    "AuditLogEntry",
    "Base",
    "CONSENT_TYPES",
    "Clinic",
    "ClinicInstructionHint",
    "ClinicProfile",
    "ConsentRecord",
    "FOLLOW_UP_STATUSES",
    "FollowUp",
    "MedicineRegimen",
    "PENDING_REPORT_STATUSES",
    "Patient",
    "PendingReportDelivery",
    "Prescription",
    "RECEPTION_STATUSES",
    "REVIEW_REQUEST_STATUSES",
    "ReceptionRequest",
    "ReviewRequest",
    "ScheduledReminder",
    "UnmatchedMessage",
]
