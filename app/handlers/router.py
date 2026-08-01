"""Conversation state machine + menu router — the webhook's single entry
point into business logic (Session 3; booking states added in Session 6).

Per inbound message:
1. Parse/strip the [ref:…] token, resolve the tenant (Session 2 pieces).
2. Inside ONE tenant_session: ensure the patient exists (first contact =
   consent + audit), load conversation state, and decide (reply, next state).
3. Only after that unit of work commits: persist the new state and send the
   reply. Consent is always on record before anything outbound.

States:
- (none/expired)               → greet + main menu        → main_menu
- main_menu                    → digit/word dispatches; 'help' re-shows the
                                 menu; free text → intent classifier
                                 (Session 5); misses → fallback + review log
- awaiting_reception_message   → acknowledge + audit the handoff → main_menu
- booking_menu / booking_pick_day / booking_pick_date / booking_pick_slot /
  booking_confirm / booking_pick_appt / booking_cancel_confirm /
  booking_offer_new            → appointment flow, owned by handlers/booking.py

Unknown/stale states self-heal to the menu.
"""
import logging

from sqlalchemy.orm import Session, sessionmaker

from app.channels.base import (
    ChannelSendError,
    InboundMessage,
    MessagingChannel,
    OutboundMessage,
)
from app.channels.factory import get_channel_for_clinic
from app.conversation import ConversationState, ConversationStore, get_conversation_store
from app.db import get_session_factory, tenant_session
from app.handlers import booking, clinic_info, medicines, menu
from app.handlers.identity import ensure_patient
from app.handlers.reply import Reply
from app.handlers.source_token import parse_source_token
from app.intent import Intent, get_intent_classifier
from app.models import Clinic, Patient
from app.repositories import audit, clinic_profiles, clinics, reception, unmatched_messages
from app.scheduling import adherence as adherence_flow
from app.scheduling import reports as reports_flow
from app.scheduling import reviews as reviews_flow

logger = logging.getLogger(__name__)

MAIN_MENU = "main_menu"
AWAITING_RECEPTION_MESSAGE = "awaiting_reception_message"

ADHERENCE_THANKS = "Great — thanks for confirming! 🙏 Take care."

# Multi-step flows own their states; the router only dispatches.
_BOOKING_STATES = {
    booking.BOOKING_MENU: booking.handle_menu,
    booking.BOOKING_HAVE_APPT: booking.handle_have_appt,
    booking.BOOKING_PICK_DAY: booking.handle_pick_day,
    booking.BOOKING_PICK_DATE: booking.handle_pick_date,
    booking.BOOKING_PICK_SLOT: booking.handle_pick_slot,
    booking.BOOKING_CONFIRM: booking.handle_confirm,
    booking.BOOKING_PICK_APPT: booking.handle_pick_appt,
    booking.BOOKING_CANCEL_CONFIRM: booking.handle_cancel_confirm,
    booking.BOOKING_OFFER_NEW: booking.handle_offer_new,
}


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
        # Active-only: a deactivated ("removed") clinic resolves to None here,
        # identical to an unregistered number — no patient-facing difference.
        clinic = clinics.get_active_clinic_by_whatsapp_number(session, msg.recipient)
    if clinic is None:
        logger.error(
            "No active clinic configured for inbound number %r — dropping "
            "message %s (seed one with scripts/create_clinic.py, or it may "
            "have been deactivated)",
            msg.recipient,
            msg.message_id,
        )
        return

    # A tapped button/list row carries an id (Session 9) — always a menu
    # digit, so taps and typed numbers route identically.
    routed_text = msg.interactive_id or token.cleaned_text

    with tenant_session(clinic.id, session_factory=factory) as session:
        patient, is_new = ensure_patient(
            session, clinic_id=clinic.id, msg=msg, token=token
        )
        current = store.get(clinic.id, msg.sender)

        # Medicine dose button tap (✅ Taken / Skipped): record adherence for
        # that exact dose and ack. Handled first — the interactive id isn't a
        # menu digit, and it's an unambiguous out-of-band action, so we keep the
        # patient in whatever state they were in (e.g. mid-booking) rather than
        # resetting them.
        dose_ack = adherence_flow.try_record_dose_tap(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            interactive_id=msg.interactive_id,
        )
        # Report-template button tap ("Send Report Here"): the tap itself
        # reopens the 24h window, so we reply immediately with the pending
        # file (or the plain notice if none was attached).
        report_result = reports_flow.try_deliver_report(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            interactive_id=msg.interactive_id,
        )
        # Two-step Google Review tap (1–5 stars): resolve the pending ask.
        review_ack = reviews_flow.try_record_review_tap(
            session,
            clinic=clinic,
            patient_id=patient.id,
            interactive_id=msg.interactive_id,
        )
        if dose_ack is not None:
            reply = Reply(dose_ack)
            next_state = current or ConversationState(MAIN_MENU)
        elif report_result is not None:
            text, media_urls = report_result
            audit.log_event(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                event_type="report_delivered_via_button",
                payload={"has_file": bool(media_urls)},
            )
            reply = Reply(text, media_urls=media_urls)
            next_state = current or ConversationState(MAIN_MENU)
        elif review_ack is not None:
            reply = Reply(review_ack)
            next_state = current or ConversationState(MAIN_MENU)
        # Adherence confirmation by TYPED reply (Session 9 fallback): "OK" to a
        # dose. Only outside multi-step flows (state main_menu or none) — during
        # booking a "yes" belongs to the booking flow, never to a check-in.
        elif (
            not msg.interactive_id
            and (current is None or current.state == MAIN_MENU)
            and adherence_flow.try_confirm_from_reply(
                session, clinic_id=clinic.id, patient_id=patient.id, text=routed_text
            )
        ):
            reply, next_state = Reply(ADHERENCE_THANKS), ConversationState(MAIN_MENU)
        else:
            reply, next_state = _route(
                session=session,
                clinic=clinic,
                patient=patient,
                is_new=is_new,
                current=current,
                text=routed_text,
                msg=msg,
            )
    if isinstance(reply, str):
        reply = Reply(reply)

    # Unit of work committed (consent/audit on record) — now the outside world.
    # One line per message in logs/bot.log: who, where they were, where they
    # ended up. States (not bodies) are the debugging breadcrumb.
    logger.info(
        "%s @ %s: %s -> %s",
        msg.sender,
        clinic.name,
        current.state if current else "(first contact/expired)",
        next_state.state,
    )
    store.set(clinic.id, msg.sender, next_state)
    # Reply from the clinic's OWN WhatsApp number when it has per-clinic Meta
    # credentials; otherwise use the channel we were handed (unchanged default).
    send_channel = get_channel_for_clinic(clinic, fallback=channel)
    try:
        send_channel.send(
            OutboundMessage(
                to=msg.sender, text=reply.text, options=reply.options,
                media_urls=reply.media_urls,
            )
        )
    except ChannelSendError as exc:
        # A rejected reply is an EXPECTED operational condition, not a crash:
        # a brand-new tenant's WhatsApp number is often still in Meta
        # development mode (only whitelisted recipients allowed, code 131030),
        # or the 24h customer-service window has closed (needs_template). Log a
        # single clean, diagnosable line — never a stack trace — so the operator
        # can tell a Meta-side policy/config refusal from a real code bug. The
        # webhook still returns 200 so Meta doesn't retry a send that will fail
        # the same way.
        if exc.needs_template:
            reason = "outside_24h_window_needs_template"
        elif exc.code == 131030:
            reason = "recipient_not_in_allowed_list (number still in Meta dev mode)"
        else:
            reason = str(exc)[:200]
        logger.warning(
            "Reply to %s @ %s not delivered (code=%s): %s",
            msg.sender, clinic.name, exc.code, reason,
        )


def _route(
    *,
    session: Session,
    clinic: Clinic,
    patient: Patient,
    is_new: bool,
    current: ConversationState | None,
    text: str,
    msg: InboundMessage,
) -> tuple[Reply | str, ConversationState]:
    """FSM step: (current state, input) → (reply, next state). May write
    (audit, appointments, …) on the open tenant session."""
    # First contact, or state expired (48h TTL): greet and (re)show the menu.
    # The message text is NOT treated as a menu choice here — the patient
    # wasn't looking at a menu when they typed it. But if it's a question we
    # can answer (e.g. "doctor ki timing kya hai"), answer it above the menu
    # instead of ignoring it (Session 9).
    if is_new or current is None:
        greeting = menu.greeting(clinic.name, is_new=is_new, patient_name=patient.name)
        intent = get_intent_classifier().classify(text) if text else None
        if intent in (Intent.TIMINGS, Intent.SERVICES):
            item = "timings" if intent is Intent.TIMINGS else "services"
            answer = _profile_reply(session, clinic, item)
            return (
                Reply(f"{answer}\n\n{greeting.text}", greeting.options),
                ConversationState(MAIN_MENU),
            )
        return greeting, ConversationState(MAIN_MENU)

    if current.state in _BOOKING_STATES:
        return _BOOKING_STATES[current.state](
            session, clinic, patient, text, current.context
        )

    if current.state == AWAITING_RECEPTION_MESSAGE:
        # Store the message text in the reception inbox (a deletable table that
        # can hold raw patient text) so staff see it on the dashboard's
        # Reception tab. The audit log still gets an id-only event — bodies
        # never go in the immutable audit log.
        if text.strip():
            reception.create(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                text=text,
                message_id=msg.message_id,
            )
        audit.log_event(
            session,
            clinic_id=clinic.id,
            patient_id=patient.id,
            event_type="reception_handoff_requested",
            payload={"message_id": msg.message_id},
        )
        return menu.RECEPTION_ACK, ConversationState(MAIN_MENU)

    if current.state == MAIN_MENU:
        if menu.is_help(text):
            return menu.menu_reply(), ConversationState(MAIN_MENU)
        choice = menu.match_choice(text)
        if choice == "1":
            return booking.start(session, clinic, patient)
        if choice == "6":
            return menu.RECEPTION_PROMPT, ConversationState(AWAITING_RECEPTION_MESSAGE)
        if choice in ("2", "3"):
            # Session 4: answered from the clinic_profiles table (operator-
            # entered, never AI-generated), read on the open tenant session.
            item = "timings" if choice == "2" else "services"
            return (
                _profile_reply(session, clinic, item),
                ConversationState(MAIN_MENU),
            )
        if choice == "4":
            # The patient's own active medicine list (from medicine_regimens).
            return (
                medicines.show(session, clinic, patient),
                ConversationState(MAIN_MENU),
            )
        if choice is not None:
            return menu.STUB_REPLIES[choice], ConversationState(MAIN_MENU)

        # Session 5: free-text intent fallback — rules first, optional LLM
        # behind them (Session 9). The router only sees the Intent enum.
        intent = get_intent_classifier().classify(text)
        logger.info(
            "Free text (%d chars) -> %s",
            len(text),
            intent.value if intent else "unmatched (saved for review)",
        )
        if intent is Intent.TIMINGS:
            return _profile_reply(session, clinic, "timings"), ConversationState(MAIN_MENU)
        if intent is Intent.SERVICES:
            return _profile_reply(session, clinic, "services"), ConversationState(MAIN_MENU)
        if intent is Intent.BOOKING:
            return booking.start(session, clinic, patient)
        if intent is Intent.RECEPTION:
            return menu.RECEPTION_PROMPT, ConversationState(AWAITING_RECEPTION_MESSAGE)
        if intent is Intent.GREETING:
            return menu.menu_reply(), ConversationState(MAIN_MENU)
        if intent is Intent.THANKS:
            return menu.THANKS_REPLY, ConversationState(MAIN_MENU)

        # Truly unmatched: log it (the review queue that tunes the rules and
        # the LLM prompt), then point back at the menu.
        if text:
            unmatched_messages.log_unmatched(
                session,
                clinic_id=clinic.id,
                patient_id=patient.id,
                text=text,
                message_id=msg.message_id,
            )
        return menu.fallback_reply(), ConversationState(MAIN_MENU)

    # Unknown/corrupt state (e.g. a state removed by a later deploy):
    # self-heal by re-greeting rather than crashing the conversation.
    logger.warning(
        "Unknown conversation state %r for patient %s — resetting to menu",
        current.state,
        patient.id,
    )
    return (
        menu.greeting(clinic.name, is_new=False, patient_name=patient.name),
        ConversationState(MAIN_MENU),
    )


def _profile_reply(session: Session, clinic: Clinic, item: str) -> str:
    """Menu items 2/3 and the TIMINGS/SERVICES intents share one read path —
    the clinic_profiles table, formatted verbatim (never AI-generated)."""
    profile = clinic_profiles.get_profile(session, clinic_id=clinic.id)
    if item == "timings":
        return clinic_info.format_timings_reply(clinic.name, profile)
    return clinic_info.format_services_reply(clinic.name, profile)
