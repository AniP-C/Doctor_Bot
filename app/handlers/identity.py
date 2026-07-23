"""Patient identity resolution (Session 2; replies moved to the Session-3
router).

First contact → create Patient with FIRST-TOUCH source/campaign (written
once, never overwritten by later tokens), log `patient_created`, and record
the `service` ConsentRecord — the act of messaging the clinic is the consent
event. raw_context keeps the verbatim first message (token included) as
evidence.
TODO (Session 15): compliance review settles the exact legal wording around
this consent basis; the *mechanics* are final here.

Repeat contact → load by (clinic_id, phone), change nothing.

Callers (the router) must run this inside a tenant_session and only send
replies AFTER that unit of work commits — consent is logged before anyone
gets messaged (non-negotiable #2).
"""
import logging
import uuid

from sqlalchemy.orm import Session

from app.channels.base import InboundMessage
from app.handlers.source_token import SourceToken
from app.models import Patient
from app.repositories import audit, consents, patients
from app.timeutil import utcnow

logger = logging.getLogger(__name__)


def ensure_patient(
    session: Session,
    *,
    clinic_id: uuid.UUID,
    msg: InboundMessage,
    token: SourceToken,
) -> tuple[Patient, bool]:
    """Load the patient for (clinic, sender), creating on first contact.
    Every call (new or returning) stamps last_inbound_at — this is what powers
    the dashboard's WhatsApp 24h reply-window indicator, so staff can see
    up front whether a send will actually go through.

    Returns (patient, is_new).
    """
    patient = patients.get_patient_by_phone(
        session, clinic_id=clinic_id, phone_e164=msg.sender
    )
    if patient is not None:
        logger.info("Returning patient %s at clinic %s", patient.id, clinic_id)
        patients.touch_last_inbound(session, patient, when=utcnow())
        return patient, False

    patient = patients.create_patient(
        session,
        clinic_id=clinic_id,
        phone_e164=msg.sender,
        source=token.source,
        campaign=token.campaign,
    )
    patients.touch_last_inbound(session, patient, when=utcnow())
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
    return patient, True
