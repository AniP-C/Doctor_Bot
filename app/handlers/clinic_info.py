"""Menu items 2 & 3: clinic timings/address and services (Session 4).

Replies are formatted VERBATIM from the clinic_profiles row — operator-
entered data, never AI-generated, never paraphrased (master plan
guardrail). Formatting (grouping days, 12-hour clock, bullets) is the only
transformation allowed between the table and the patient.
"""
from app.models import ClinicProfile

_DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_DAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

TIMINGS_NOT_SET = (
    "Our timings aren't listed here yet — please ask reception (menu option 6)."
)
SERVICES_NOT_SET = (
    "Our services aren't listed here yet — please ask reception (menu option 6)."
)


def _fmt_time(hhmm: str) -> str:
    hour, minute = int(hhmm[:2]), hhmm[3:]
    suffix = "am" if hour < 12 else "pm"
    hour12 = hour % 12 or 12
    return f"{hour12}:{minute} {suffix}"


def _fmt_ranges(ranges: list) -> str:
    if not ranges:
        return "Closed"
    return ", ".join(f"{_fmt_time(start)}–{_fmt_time(end)}" for start, end in ranges)


def _timing_lines(timings: dict) -> list[str]:
    """One line per run of consecutive days with identical hours:
    'Mon–Sat: 9:00 am–1:00 pm, 5:00 pm–8:00 pm' / 'Sun: Closed'."""
    groups: list[tuple[int, int, list]] = []  # (first day idx, last day idx, ranges)
    for i, day in enumerate(_DAY_KEYS):
        ranges = timings.get(day, [])
        if groups and groups[-1][2] == ranges and groups[-1][1] == i - 1:
            groups[-1] = (groups[-1][0], i, ranges)
        else:
            groups.append((i, i, ranges))
    lines = []
    for first, last, ranges in groups:
        label = _DAY_LABELS[first] if first == last else f"{_DAY_LABELS[first]}–{_DAY_LABELS[last]}"
        lines.append(f"{label}: {_fmt_ranges(ranges)}")
    return lines


def format_timings_reply(clinic_name: str, profile: ClinicProfile | None) -> str:
    maps_url = getattr(profile, "maps_url", None) if profile else None
    if profile is None or (not profile.timings and not profile.address and not maps_url):
        return TIMINGS_NOT_SET
    parts = [f"{clinic_name} — timings & address", ""]
    if profile.timings:
        parts.extend(_timing_lines(profile.timings))
    if profile.address:
        if profile.timings:
            parts.append("")
        parts.append(f"Address: {profile.address}")
    if maps_url:
        # A tappable Google Maps link for directions — operator-entered, sent
        # verbatim (never AI-generated), same as the address.
        parts.append(f"📍 Directions: {maps_url}")
    return "\n".join(parts)


def format_services_reply(clinic_name: str, profile: ClinicProfile | None) -> str:
    if profile is None or not profile.services:
        return SERVICES_NOT_SET
    # Bullets, not numbers — digits are reserved for menu navigation.
    lines = [f"Services at {clinic_name}:", ""]
    for service in profile.services:
        name = service.get("name", "").strip()
        description = (service.get("description") or "").strip()
        lines.append(f"• {name} — {description}" if description else f"• {name}")
    lines.append("")
    lines.append("Reply 1 to book an appointment, or 'help' for the menu.")
    return "\n".join(lines)
