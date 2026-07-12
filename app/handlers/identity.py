"""Session 2: source-tracked entry & patient identity.

Replaces the Session-0 echo. Flow per inbound message:

1. Parse (and strip) the `[ref:source-campaign]` attribution token.
2. Resolve the tenant: recipient number → Clinic (registry lookup, no
   tenant context yet — see docs/architecture.md on why `clinics` is
   outside RLS).
3. Inside ONE tenant_session:
   - returning patient (phone + clinic) → load, change nothing;
   - first contact → create Patient with FIRST-TOUCH source/campaign
     (written once, never overwritten by later tokens), log
     `patient_created`, and record the `service` ConsentRecord — the act
     of messaging the clinic is the consent event. raw_context keeps the
     verbatim first message (token included) as evidence.
     TODO (Session 15): compliance review settles the exact legal wording
     around this consent basis; the *mechanics* are final here.
4. Reply with a plain-text acknowledgement AFTER the unit of work has
   committed — consent must be logged before we message anyone
   (non-negotiable #2). The real menu replaces this ack in Session 3.

Still only MessagingChannel + neutral models — no provider imports.
"""
import logging

from sqlalchemy.orm import Session, sessionmaker

from app.channels.base import InboundMessage, MessagingChannel, OutboundMessage
from app.db import get_session_factory, tenant_session
from app.handlers.source_token import parse_source_token
from app.repositories import audit, clinics, consents, patients

logger = logging.getLogger(__name__)


def handle_message(
    channel: MessagingChannel,
    msg: InboundMessage,
    *,
    session_factory: sessionmaker[Session] | None = None,
) -> None:
    factory = session_factory or get_session_factory()
    token = parse_source_token(msg.text)

    # Tenant resolution comes first; everything after runs as that clinic.
    with factory() as session:
        clinic = clinics.get_clinic_by_whatsapp_number(session, msg.recipient)
    if clinic is None:
        # Nothing sensible to reply — we don't know which clinic this is.
        # Seed one with scripts/create_clinic.py (dev) before pointing the
        # webhook here.
        logger.error(
            "No clinic configured for inbound number %r — dropping message %s",
            msg.recipient,
            msg.message_id,
        )
        return
    clinic_id, clinic_name = clinic.id, clinic.name

    with tenant_session(clinic_id, session_factory=factory) as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic_id, phone_e164=msg.sender
        )
        is_new = patient is None
        if is_new:
            patient = patients.create_patient(
                session,
                clinic_id=clinic_id,
                phone_e164=msg.sender,
                source=token.source,
                campaign=token.campaign,
            )
            audit.log_event(
                session,
                clinic_id=clinic_id,
                patient_id=patient.id,
                event_type="patient_created",
                payload={"source": token.source, "campaign": token.campaign},
            )
            consents.record_consent(
                session,
                clinic_id=clinic_id,
                patient_id=patient.id,
                consent_type="service",
                channel=msg.channel,
                raw_context=msg.text,  # verbatim, token included — evidence
            )
            audit.log_event(
                session,
                clinic_id=clinic_id,
                patient_id=patient.id,
                event_type="consent_granted",
                payload={"consent_type": "service", "channel": msg.channel},
            )
            logger.info(
                "New patient %s at clinic %s (source=%s campaign=%s)",
                patient.id,
                clinic_id,
                token.source,
                token.campaign,
            )
        else:
            logger.info("Returning patient %s at clinic %s", patient.id, clinic_id)

    # The unit of work above has committed: consent is on record BEFORE any
    # outbound message. Keep this ordering in every future handler.
    if is_new:
        reply = (
            f"Namaste! Welcome to {clinic_name}. You're registered for "
            "appointment updates and reminders from the clinic. "
            "The full menu is coming soon."
        )
    else:
        reply = f"Welcome back to {clinic_name}! The full menu is coming soon."
    channel.send(OutboundMessage(to=msg.sender, text=reply))
