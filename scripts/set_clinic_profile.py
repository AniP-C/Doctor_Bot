"""Operator CLI: seed or edit a clinic's profile (timings/address/services).

This is the Session-4 "simple admin path" — no dashboard yet (Phase 3).
Menu items 2 and 3 answer from exactly what you set here, verbatim.

Usage (uses DATABASE_URL from env/.env):
    python -m scripts.set_clinic_profile \
        --whatsapp-number "+14155238886" --profile-json scripts/example_profile.json

The JSON file may contain any subset of {address, timings, services};
only the keys present are updated (partial edits are fine). Shapes:

    {
      "address": "12 MG Road, Indore 452001",
      "timings": {"mon": [["09:00","13:00"], ["17:00","20:00"]], "sun": []},
      "services": [{"name": "Eye checkup", "description": "..."}]
    }

Days omitted from "timings" are treated as closed when displayed.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from app.db import get_session_factory, tenant_session
from app.handlers.clinic_info import format_services_reply, format_timings_reply
from app.repositories import clinic_profiles, clinics

DAY_KEYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def parse_profile_data(raw: Any) -> dict[str, Any]:
    """Validate the profile JSON. Returns {address?, timings?, services?}
    (only the keys present in the input). Raises ValueError listing every
    problem — patients will see this data, so it fails loudly, not softly."""
    problems: list[str] = []
    if not isinstance(raw, dict):
        raise ValueError("profile JSON must be an object")
    unknown = set(raw) - {"address", "timings", "services", "maps_url"}
    if unknown:
        problems.append(f"unknown keys: {sorted(unknown)}")

    result: dict[str, Any] = {}

    if "address" in raw:
        if not isinstance(raw["address"], str) or not raw["address"].strip():
            problems.append("address must be a non-empty string")
        else:
            result["address"] = raw["address"].strip()

    if "maps_url" in raw:
        if not isinstance(raw["maps_url"], str) or not raw["maps_url"].strip():
            problems.append("maps_url must be a non-empty string")
        else:
            result["maps_url"] = raw["maps_url"].strip()

    if "timings" in raw:
        timings = raw["timings"]
        if not isinstance(timings, dict):
            problems.append("timings must be an object of weekday -> ranges")
        else:
            for day, ranges in timings.items():
                if day not in DAY_KEYS:
                    problems.append(f"timings: unknown day {day!r} (use {sorted(DAY_KEYS)})")
                    continue
                if not isinstance(ranges, list):
                    problems.append(f"timings[{day!r}] must be a list of [open, close] pairs")
                    continue
                for pair in ranges:
                    if (
                        not isinstance(pair, list)
                        or len(pair) != 2
                        or not all(isinstance(t, str) and _TIME_RE.match(t) for t in pair)
                    ):
                        problems.append(
                            f"timings[{day!r}]: each range must be [\"HH:MM\", \"HH:MM\"] (24h), got {pair!r}"
                        )
                    elif pair[0] >= pair[1]:
                        problems.append(f"timings[{day!r}]: open must be before close, got {pair!r}")
            if not problems:
                result["timings"] = timings

    if "services" in raw:
        services = raw["services"]
        if not isinstance(services, list) or not services:
            problems.append("services must be a non-empty list")
        else:
            for i, service in enumerate(services):
                if not isinstance(service, dict) or not str(service.get("name", "")).strip():
                    problems.append(f"services[{i}] needs at least a non-empty 'name'")
                elif set(service) - {"name", "description"}:
                    problems.append(f"services[{i}]: only 'name' and 'description' are allowed")
            if not problems:
                result["services"] = services

    if problems:
        raise ValueError("; ".join(problems))
    if not result:
        raise ValueError("profile JSON contains none of address/timings/services")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--whatsapp-number", required=True, help="Clinic's registered number, E.164")
    parser.add_argument("--profile-json", required=True, help="Path to the profile JSON file")
    args = parser.parse_args()

    try:
        data = parse_profile_data(json.loads(Path(args.profile_json).read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"Invalid profile: {exc}", file=sys.stderr)
        raise SystemExit(1)

    factory = get_session_factory()
    with factory() as session:
        clinic = clinics.get_clinic_by_whatsapp_number(session, args.whatsapp_number)
    if clinic is None:
        print(
            f"No clinic registered for {args.whatsapp_number} — "
            "run scripts.create_clinic first.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    with tenant_session(clinic.id, session_factory=factory) as session:
        profile = clinic_profiles.upsert_profile(session, clinic_id=clinic.id, **data)
        session.flush()
        print(f"Profile updated for {clinic.name} ({sorted(data)}). Patients will see:\n")
        print(format_timings_reply(clinic.name, profile))
        print()
        print(format_services_reply(clinic.name, profile))


if __name__ == "__main__":
    main()
