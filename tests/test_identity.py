"""Session 2 acceptance tests: source-tracked entry & patient identity.

Uses a FakeChannel (no network) + the migrated-SQLite session_factory from
conftest — the handler only ever sees the MessagingChannel interface.
"""
import pytest
from sqlalchemy import func, select

from app.channels.base import InboundMessage, MessagingChannel, OutboundMessage
from app.handlers.identity import handle_message
from app.models import ConsentRecord, Patient
from app.repositories import audit, clinics, consents, patients

CLINIC_NUMBER = "+14155238886"
PATIENT_PHONE = "+919812345678"


class FakeChannel(MessagingChannel):
    name = "fake"

    def __init__(self, fail_sends: bool = False):
        self.sent: list[OutboundMessage] = []
        self.fail_sends = fail_sends

    def parse_inbound(self, payload: dict) -> InboundMessage:  # pragma: no cover
        raise NotImplementedError

    def send(self, message: OutboundMessage) -> str:
        if self.fail_sends:
            raise RuntimeError("simulated provider outage")
        self.sent.append(message)
        return f"FAKE{len(self.sent)}"


def _inbound(text: str, *, sender: str = PATIENT_PHONE, recipient: str = CLINIC_NUMBER,
             message_id: str = "SM1") -> InboundMessage:
    return InboundMessage(
        channel="fake",
        sender=sender,
        text=text,
        message_id=message_id,
        recipient=recipient,
        raw={"Body": text},
    )


@pytest.fixture()
def clinic(session_factory):
    with session_factory() as session:
        created = clinics.create_clinic(
            session, name="Mehra Eye Clinic", whatsapp_number=CLINIC_NUMBER
        )
        session.commit()
    return created


def _patient_count(session_factory) -> int:
    with session_factory() as session:
        return session.execute(select(func.count(Patient.id))).scalar_one()


def test_first_contact_with_token(session_factory, clinic):
    """Fresh number + `Hi Dr Mehra [ref:qr-reception]` → patient with
    source=qr, campaign=reception, service consent, audit trail, ack."""
    channel = FakeChannel()
    handle_message(channel, _inbound("Hi Dr Mehra [ref:qr-reception]"),
                   session_factory=session_factory)

    with session_factory() as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE
        )
        assert patient is not None
        assert patient.source == "qr"
        assert patient.campaign == "reception"

        assert consents.has_active_consent(
            session, clinic_id=clinic.id, patient_id=patient.id, consent_type="service"
        )
        [consent] = consents.list_consents(
            session, clinic_id=clinic.id, patient_id=patient.id
        )
        # Verbatim first message (token included) kept as consent evidence.
        assert consent.raw_context == "Hi Dr Mehra [ref:qr-reception]"
        assert consent.channel == "fake"

        events = {e.event_type for e in audit.list_events(session, clinic_id=clinic.id)}
        assert {"patient_created", "consent_granted"} <= events

    [reply] = channel.sent
    assert reply.to == PATIENT_PHONE
    assert "[ref:" not in reply.text          # token never echoed back
    assert "Mehra Eye Clinic" in reply.text


def test_returning_patient_recognized_not_duplicated(session_factory, clinic):
    channel = FakeChannel()
    handle_message(channel, _inbound("Hi [ref:qr-reception]", message_id="SM1"),
                   session_factory=session_factory)
    # Later message with a DIFFERENT token: first-touch must not change.
    handle_message(channel, _inbound("Need an appointment [ref:web-booking]",
                                     message_id="SM2"),
                   session_factory=session_factory)

    assert _patient_count(session_factory) == 1
    with session_factory() as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE
        )
        assert patient.source == "qr"          # first touch wins
        assert patient.campaign == "reception"
        consent_count = session.execute(
            select(func.count(ConsentRecord.id))
        ).scalar_one()
        assert consent_count == 1              # no duplicate consent record

    assert len(channel.sent) == 2
    assert "Welcome back" in channel.sent[1].text


def test_message_without_token_still_works(session_factory, clinic):
    channel = FakeChannel()
    handle_message(channel, _inbound("Hello doctor"), session_factory=session_factory)

    with session_factory() as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE
        )
        assert patient is not None
        assert patient.source is None and patient.campaign is None
        assert consents.has_active_consent(
            session, clinic_id=clinic.id, patient_id=patient.id, consent_type="service"
        )
    assert len(channel.sent) == 1


def test_unknown_clinic_number_drops_message(session_factory, clinic):
    channel = FakeChannel()
    handle_message(channel, _inbound("Hi", recipient="+10000000000"),
                   session_factory=session_factory)
    assert channel.sent == []
    assert _patient_count(session_factory) == 0


def test_consent_is_committed_before_any_send(session_factory, clinic):
    """Non-negotiable #2: consent is logged before messaging. If the provider
    send blows up, the patient + consent must already be on record."""
    channel = FakeChannel(fail_sends=True)
    with pytest.raises(RuntimeError, match="simulated provider outage"):
        handle_message(channel, _inbound("Hi [ref:qr-reception]"),
                       session_factory=session_factory)

    with session_factory() as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE
        )
        assert patient is not None
        assert consents.has_active_consent(
            session, clinic_id=clinic.id, patient_id=patient.id, consent_type="service"
        )
