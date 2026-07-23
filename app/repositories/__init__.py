"""Data access lives here so handlers never write inline SQL/ORM queries.

Rules for every repository function:
- Takes the Session as the first argument (the caller owns the transaction —
  typically a `with tenant_session(clinic_id) as session:` block).
- Any query touching tenant data REQUIRES an explicit clinic_id filter,
  even though Postgres RLS also enforces it. Belt and braces.
- flush(), don't commit(): the unit of work commits once, at the end.
"""
from app.repositories import (
    appointments,
    audit,
    clinic_profiles,
    clinics,
    consents,
    patients,
    pending_reports,
    reception,
    regimens,
    reminders,
    review_requests,
    unmatched_messages,
)

__all__ = [
    "appointments",
    "audit",
    "clinic_profiles",
    "clinics",
    "consents",
    "patients",
    "pending_reports",
    "reception",
    "regimens",
    "reminders",
    "review_requests",
    "unmatched_messages",
]
