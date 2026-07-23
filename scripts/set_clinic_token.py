"""Operator CLI: set (or rotate) a clinic's dashboard token.

Each clinic can have its own dashboard bearer token. Logging into the staff
dashboard with it scopes the whole session to THAT clinic only (no clinic
picker, no other clinic's data). The shared INTERNAL_API_TOKEN remains the
admin token that sees every clinic.

Usage (uses DATABASE_URL from env/.env):
    python -m scripts.set_clinic_token --whatsapp-number "+14155238886"
        [--token "<explicit-token>"]     # omit to auto-generate a strong one

Prints the token ONCE — hand it to that clinic; it's stored as-is. Re-running
rotates it (the old token stops working immediately).
"""
import argparse
import secrets

from app.db import get_session_factory
from app.repositories import clinics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--whatsapp-number",
        required=True,
        help="The clinic's dedicated WhatsApp number, E.164 with +",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Explicit token to set; omit to auto-generate a 32-byte urlsafe one",
    )
    args = parser.parse_args()

    token = args.token or secrets.token_urlsafe(32)
    if len(token) > 64:
        parser.error("token must be at most 64 characters")

    factory = get_session_factory()
    with factory() as session:
        clinic = clinics.get_clinic_by_whatsapp_number(session, args.whatsapp_number)
        if clinic is None:
            parser.error(
                f"No clinic registered for {args.whatsapp_number} — create it first "
                "with scripts.create_clinic"
            )
        clinics.set_dashboard_token(session, clinic, token)
        session.commit()

    print(f"Dashboard token for {clinic.name} <{clinic.whatsapp_number}>:")
    print(f"  {token}")
    print("Give this to the clinic. It scopes the dashboard to this clinic only.")


if __name__ == "__main__":
    main()
