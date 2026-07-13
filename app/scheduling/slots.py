"""Available-slot generation from the clinic profile's weekly hours.

POC approach (Session 6): slots are *computed* from clinic_profiles.timings
— there is no separate availability table, and no calendar/EMR sync (that's
a Phase 3 upgrade; keep this module as the seam for it). Fixed slot length;
per-clinic durations arrive with the clinic dashboard.
"""
from datetime import datetime, time, timedelta, timezone
from typing import Iterable
from zoneinfo import ZoneInfo

SLOT_MINUTES = 30

_DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _parse_hhmm(value: str) -> time:
    return time(int(value[:2]), int(value[3:5]))


def generate_slots(
    timings: dict,
    tz_name: str,
    *,
    start_from: datetime,
    days: int = 7,
    limit: int = 6,
    exclude: Iterable[datetime] = (),
) -> list[datetime]:
    """The next `limit` free slot starts within `days`, as aware-UTC
    datetimes, soonest first. `exclude` = already-booked starts (UTC)."""
    tz = ZoneInfo(tz_name)
    start_local = start_from.astimezone(tz)
    taken = {dt.astimezone(timezone.utc) for dt in exclude}
    slots: list[datetime] = []

    for offset in range(days):
        day = (start_local + timedelta(days=offset)).date()
        for range_start, range_end in timings.get(_DAY_KEYS[day.weekday()], []):
            cursor = datetime.combine(day, _parse_hhmm(range_start), tzinfo=tz)
            end = datetime.combine(day, _parse_hhmm(range_end), tzinfo=tz)
            while cursor + timedelta(minutes=SLOT_MINUTES) <= end:
                if cursor > start_local:
                    as_utc = cursor.astimezone(timezone.utc)
                    if as_utc not in taken:
                        slots.append(as_utc)
                        if len(slots) >= limit:
                            return slots
                cursor += timedelta(minutes=SLOT_MINUTES)
    return slots
