"""Operator CLI: set a clinic's Google review link.

Sent to a patient when they tap "😊 Great" on the automatic post-visit
review check-in (app/scheduling/reviews.py) — 3 hours after staff mark an
appointment "visited" on the dashboard. Until this is set, a positive tap
gets a plain thank-you with no link (a warning is logged so you notice).

Usage (uses DATABASE_URL from env/.env):
    python -m scripts.set_google_review_url \
        --whatsapp-number "+14155238886" --url "https://g.page/r/xxxxx/review"

Re-run to change it later; there's no separate "clear" (same partial-update
convention as scripts/set_clinic_profile.py's address/timings/services).
"""
import argparse

from app.db import get_session_factory, tenant_session
from app.repositories import clinic_profiles, clinics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--whatsapp-number", required=True, help="Clinic's registered number, E.164")
    parser.add_argument("--url", required=True, help="Google review link")
    args = parser.parse_args()
    if not args.url.strip():
        parser.error("--url must be non-empty")

    factory = get_session_factory()
    with factory() as session:
        clinic = clinics.get_clinic_by_whatsapp_number(session, args.whatsapp_number)
    if clinic is None:
        parser.error(
            f"No clinic registered for {args.whatsapp_number} — "
            "run scripts.create_clinic first."
        )

    with tenant_session(clinic.id, session_factory=factory) as session:
        clinic_profiles.upsert_profile(
            session, clinic_id=clinic.id, google_review_url=args.url.strip()
        )
        session.commit()

    print(f"Google review link set for {clinic.name}: {args.url.strip()}")


if __name__ == "__main__":
    main()
