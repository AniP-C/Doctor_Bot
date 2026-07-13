"""Datetime hygiene.

Rule: datetimes are timezone-aware UTC everywhere in the app; clinic-local
time exists only at the display/parsing edges (using Clinic.timezone).

SQLite (unit tests / POC dev DB) stores DATETIME without an offset and
returns naive values — ensure_utc() re-attaches UTC on the way out so
comparisons and formatting behave identically on SQLite and Postgres
(where timestamptz keeps awareness natively).
"""
from datetime import datetime, timezone


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
