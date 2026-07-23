"""Session 2 acceptance criteria, proven through the current entry point
(the Session-3 router): first contact creates patient + consent + audit
before any send; returning patients are recognized; tokens never leak into
replies. Menu/state specifics live in test_router.py.
"""
import pytest
from sqlalchemy import func, select

from app.conversation import InMemoryConversationStore
from app.handlers.router import handle_message
from app.models import ConsentRecord, Patient
from app.repositories import audit, consents, patients
from tests.conftest import PATIENT_PHONE, FakeChannel, make_inbound


def _patient_count(session_factory) -> int:
    with session_factory() as session:
        return session.execute(select(func.count(Patient.id))).scalar_one()


def test_first_contact_with_token(session_factory, clinic):
    """Fresh number + `Hi Dr Mehra [ref:qr-reception]` → patient with
    source=qr, campaign=reception, service consent, audit trail, greeting."""
    channel = FakeChannel()
    handle_message(
        channel,
        make_inbound("Hi Dr Mehra [ref:qr-reception]"),
        session_factory=session_factory,
        store=InMemoryConversationStore(),
    )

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
    handle_message(
        channel,
        make_inbound("Hi [ref:qr-reception]", message_id="SM1"),
        session_factory=session_factory,
        store=InMemoryConversationStore(),
    )
    # Days later (conversation state expired), a DIFFERENT token: recognized,
    # not duplicated, and first-touch attribution must not change.
    handle_message(
        channel,
        make_inbound("Need an appointment [ref:web-booking]", message_id="SM2"),
        session_factory=session_factory,
        store=InMemoryConversationStore(),  # fresh store = expired state
    )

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
    handle_message(
        channel,
        make_inbound("Hello doctor"),
        session_factory=session_factory,
        store=InMemoryConversationStore(),
    )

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


def test_last_inbound_at_stamped_on_every_message(session_factory, clinic):
    """Drives the dashboard's WhatsApp 24h reply-window indicator: every
    inbound message (new contact and every return visit) must stamp it."""
    channel = FakeChannel()
    handle_message(
        channel, make_inbound("Hi", message_id="SM1"),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    with session_factory() as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE
        )
        first_stamp = patient.last_inbound_at
        assert first_stamp is not None

    handle_message(
        channel, make_inbound("Still here", message_id="SM2"),
        session_factory=session_factory, store=InMemoryConversationStore(),
    )
    with session_factory() as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE
        )
        assert patient.last_inbound_at is not None
        assert patient.last_inbound_at >= first_stamp


def test_unknown_clinic_number_drops_message(session_factory, clinic):
    channel = FakeChannel()
    handle_message(
        channel,
        make_inbound("Hi", recipient="+10000000000"),
        session_factory=session_factory,
        store=InMemoryConversationStore(),
    )
    assert channel.sent == []
    assert _patient_count(session_factory) == 0


def test_consent_is_committed_before_any_send(session_factory, clinic):
    """Non-negotiable #2: consent is logged before messaging. If the provider
    send blows up, the patient + consent must already be on record."""
    channel = FakeChannel(fail_sends=True)
    with pytest.raises(RuntimeError, match="simulated provider outage"):
        handle_message(
            channel,
            make_inbound("Hi [ref:qr-reception]"),
            session_factory=session_factory,
            store=InMemoryConversationStore(),
        )

    with session_factory() as session:
        patient = patients.get_patient_by_phone(
            session, clinic_id=clinic.id, phone_e164=PATIENT_PHONE
        )
        assert patient is not None
        assert consents.has_active_consent(
            session, clinic_id=clinic.id, patient_id=patient.id, consent_type="service"
        )
