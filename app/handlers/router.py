"""Session 3: conversation state machine + menu router — the webhook's
single entry point into business logic.

Per inbound message:
1. Parse/strip the [ref:…] token, resolve the tenant (Session 2 pieces).
2. Inside ONE tenant_session: ensure the patient exists (first contact =
   consent + audit), load conversation state, and decide (reply, next state).
3. Only after that unit of work commits: persist the new state and send the
   reply. Consent is always on record before anything outbound.

States:
- (none/expired)               → greet + main menu        → main_menu
- main_menu                    → digit/word dispatches; 'help' re-shows the
                                 menu; anything else → fallback text
- awaiting_reception_message   → acknowledge + audit the handoff → main_menu
  (two-step flow — proves state survives across separate messages)

Items 1–5 are stubbed until Sessions 4–10 fill them in. Free-text intent
matching (Session 5) plugs into the fallback branch.
"""
import logging

from sqlalchemy.orm import Session, sessionmaker

from app.channels.base import InboundMessage, MessagingChannel, OutboundMessage
from app.conversation import ConversationState, ConversationStore, get_conversation_store
from app.db import get_session_factory, tenant_session
from app.handlers import clinic_info, menu
from app.handlers.identity import ensure_patient
from app.handlers.source_token import parse_source_token
from app.intent import Intent, get_intent_classifier
from app.repositories import audit, clinic_profiles, clinics, unmatched_messages

logger = logging.getLogger(__name__)

MAIN_MENU = "main_menu"
AWAITING_RECEPTION_MESSAGE = "awaiting_reception_message"


def handle_message(
    channel: MessagingChannel,
    msg: InboundMessage,
    *,
    session_factory: sessionmaker[Session] | None = None,
    store: ConversationStore | None = None,
) -> None:
    factory = session_factory or get_session_factory()
    store = store or get_conversation_store()
    token = parse_source_token(msg.text)

    with factory() as session:
        clinic = clinics.get_clinic_by_whatsapp_number(session, msg.recipient)
    if clinic is None:
        logger.error(
            "No clinic configured for inbound number %r — dropping message %s "
            "(seed one with scripts/create_clinic.py)",
            msg.recipient,
            msg.message_id,
        )
        return
    clinic_id, clinic_name = clinic.id, clinic.name

    with tenant_session(clinic_id, session_factory=factory) as session:
        patient, is_new = ensure_patient(
            session, clinic_id=clinic_id, msg=msg, token=token
        )
        current = store.get(clinic_id, msg.sender)
        reply, next_state = _route(
            session=session,
            clinic_id=clinic_id,
            clinic_name=clinic_name,
            patient_id=patient.id,
            patient_name=patient.name,
            is_new=is_new,
            current=current,
            text=token.cleaned_text,
            msg=msg,
        )

    # Unit of work committed (consent/audit on record) — now the outside world.
    store.set(clinic_id, msg.sender, next_state)
    channel.send(OutboundMessage(to=msg.sender, text=reply))


def _route(
    *,
    session: Session,
    clinic_id,
    clinic_name: str,
    patient_id,
    patient_name: str | None,
    is_new: bool,
    current: ConversationState | None,
    text: str,
    msg: InboundMessage,
) -> tuple[str, ConversationState]:
    """Pure-ish FSM step: (current state, input) → (reply, next state).
    May log audit events on the open tenant session."""
    # First contact, or state expired (48h TTL): greet and (re)show the menu.
    # The message text itself is NOT treated as a menu choice here — the
    # patient wasn't looking at a menu when they typed it.
    if is_new or current is None:
        return (
            menu.greeting(clinic_name, is_new=is_new, patient_name=patient_name),
            ConversationState(MAIN_MENU),
        )

    if current.state == AWAITING_RECEPTION_MESSAGE:
        # Id only in the audit payload — message bodies never go in the
        # (immutable) audit log. Reception reads the actual text in the
        # WhatsApp thread; a proper relay/inbox is a later session.
        audit.log_event(
            session,
            clinic_id=clinic_id,
            patient_id=patient_id,
            event_type="reception_handoff_requested",
            payload={"message_id": msg.message_id},
        )
        return menu.RECEPTION_ACK, ConversationState(MAIN_MENU)

    if current.state == MAIN_MENU:
        if menu.is_help(text):
            return (
                "What would you like to do?\n" + menu.MENU_TEXT,
                ConversationState(MAIN_MENU),
            )
        choice = menu.match_choice(text)
        if choice == "6":
            return menu.RECEPTION_PROMPT, ConversationState(AWAITING_RECEPTION_MESSAGE)
        if choice in ("2", "3"):
            # Session 4: answered from the clinic_profiles table (operator-
            # entered, never AI-generated), read on the open tenant session.
            item = "timings" if choice == "2" else "services"
            return (
                _profile_reply(session, clinic_id, clinic_name, item),
                ConversationState(MAIN_MENU),
            )
        if choice is not None:
            return menu.STUB_REPLIES[choice], ConversationState(MAIN_MENU)

        # Session 5: free-text intent fallback — deterministic rules only
        # (no LLM in the chat path; v2 swaps the classifier, not the router).
        intent = get_intent_classifier().classify(text)
        if intent is Intent.TIMINGS:
            return (
                _profile_reply(session, clinic_id, clinic_name, "timings"),
                ConversationState(MAIN_MENU),
            )
        if intent is Intent.SERVICES:
            return (
                _profile_reply(session, clinic_id, clinic_name, "services"),
                ConversationState(MAIN_MENU),
            )
        if intent is Intent.RECEPTION:
            return menu.RECEPTION_PROMPT, ConversationState(AWAITING_RECEPTION_MESSAGE)
        if intent is Intent.GREETING:
            return (
                "What would you like to do?\n" + menu.MENU_TEXT,
                ConversationState(MAIN_MENU),
            )
        if intent is Intent.THANKS:
            return menu.THANKS_REPLY, ConversationState(MAIN_MENU)

        # Truly unmatched: log it (the review queue that tunes the rules and
        # feeds the v2 LLM classifier), then point back at the menu.
        if text:
            unmatched_messages.log_unmatched(
                session,
                clinic_id=clinic_id,
                patient_id=patient_id,
                text=text,
                message_id=msg.message_id,
            )
        return menu.FALLBACK_TEXT, ConversationState(MAIN_MENU)

    # Unknown/corrupt state (e.g. a state removed by a later deploy):
    # self-heal by re-greeting rather than crashing the conversation.
    logger.warning(
        "Unknown conversation state %r for patient %s — resetting to menu",
        current.state,
        patient_id,
    )
    return (
        menu.greeting(clinic_name, is_new=False, patient_name=patient_name),
        ConversationState(MAIN_MENU),
    )


def _profile_reply(session: Session, clinic_id, clinic_name: str, item: str) -> str:
    """Menu items 2/3 and the TIMINGS/SERVICES intents share one read path —
    the clinic_profiles table, formatted verbatim (never AI-generated)."""
    profile = clinic_profiles.get_profile(session, clinic_id=clinic_id)
    if item == "timings":
        return clinic_info.format_timings_reply(clinic_name, profile)
    return clinic_info.format_services_reply(clinic_name, profile)
