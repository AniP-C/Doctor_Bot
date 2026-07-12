"""Operator CLI: register a clinic (tenant) so inbound messages resolve.

The identity handler maps the inbound `To` number to a Clinic row; until a
clinic exists for your sandbox/sender number, every message is dropped with
an error log. For the Twilio sandbox that number is +14155238886.

Usage (uses DATABASE_URL from env/.env):
    python -m scripts.create_clinic --name "Mehra Eye Clinic" \
        --whatsapp-number "+14155238886" [--timezone Asia/Kolkata]

Idempotent: if the number is already registered, prints the existing clinic.
Session 4 extends this into the full clinic-profile seed (timings, services).
"""
import argparse

from app.db import get_session_factory
from app.repositories import clinics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True, help="Clinic display name")
    parser.add_argument(
        "--whatsapp-number",
        required=True,
        help="Dedicated WhatsApp number, E.164 with + (sandbox: +14155238886)",
    )
    parser.add_argument("--timezone", default="Asia/Kolkata")
    args = parser.parse_args()

    factory = get_session_factory()
    with factory() as session:
        existing = clinics.get_clinic_by_whatsapp_number(session, args.whatsapp_number)
        if existing is not None:
            print(f"Already registered: {existing.id}  {existing.name}  <{existing.whatsapp_number}>")
            return
        clinic = clinics.create_clinic(
            session,
            name=args.name,
            whatsapp_number=args.whatsapp_number,
            timezone=args.timezone,
        )
        session.commit()
        print(f"Created clinic {clinic.id}  {clinic.name}  <{clinic.whatsapp_number}>")


if __name__ == "__main__":
    main()
