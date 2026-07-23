"""Datetime hygiene.

Rule: datetimes are timezone-aware UTC everywhere in the app; clinic-local
time exists only at the display/parsing edges (using Clinic.timezone).

SQLite (unit tests / POC dev DB) stores DATETIME without an offset and
returns naive values — ensure_utc() re-attaches UTC on the way out so
comparisons and formatting behave identically on SQLite and Postgres
(where timestamptz keeps awareness natively).
"""
from datetime import datetime, timedelta, timezone


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# WhatsApp only allows free-form business-initiated replies within this many
# hours of the patient's last message (the "24-hour window"); a platform
# rule, not a setting. Past it, a send needs an approved message template.
REPLY_WINDOW_HOURS = 24


def reply_window_closes_at(last_inbound_at: datetime | None) -> datetime | None:
    if last_inbound_at is None:
        return None
    return ensure_utc(last_inbound_at) + timedelta(hours=REPLY_WINDOW_HOURS)


def reply_window_open(last_inbound_at: datetime | None, *, now: datetime | None = None) -> bool:
    """Whether a free-form WhatsApp send would go through right now."""
    closes_at = reply_window_closes_at(last_inbound_at)
    if closes_at is None:
        return False
    return (now or utcnow()) < closes_at
