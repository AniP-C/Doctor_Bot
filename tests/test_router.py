"""Session 3 acceptance tests: menu shown; distinct routing per digit; state
persists across separate messages (two-step reception flow); unmatched input
falls back instead of crashing.
"""
import pytest

from app.conversation import InMemoryConversationStore
from app.handlers import clinic_info, medicines, menu
from app.handlers.router import handle_message
from app.repositories import audit
from tests.conftest import FakeChannel, make_inbound


@pytest.fixture()
def store():
    return InMemoryConversationStore()


@pytest.fixture()
def channel():
    return FakeChannel()


def _send(channel, store, session_factory, text, message_id="SM1"):
    handle_message(
        channel,
        make_inbound(text, message_id=message_id),
        session_factory=session_factory,
        store=store,
    )
    return channel.sent[-1].as_plain_text()


def test_first_message_shows_menu(session_factory, clinic, channel, store):
    reply = _send(channel, store, session_factory, "Hi [ref:qr-reception]")
    assert "1. Book appointment" in reply
    assert "6. Talk to reception" in reply
    assert "[ref:" not in reply


def test_menu_choices_route_distinctly(session_factory, clinic, channel, store):
    _send(channel, store, session_factory, "Hi")                    # → main_menu
    # No profile seeded here: item 2 answers with its graceful fallback —
    # still observably distinct from item 4's medicine list (empty here).
    reply_2 = _send(channel, store, session_factory, "2")
    reply_4 = _send(channel, store, session_factory, "4")
    assert reply_2 == clinic_info.TIMINGS_NOT_SET
    assert reply_4 == medicines.EMPTY_TEXT
    assert reply_2 != reply_4


def test_spelled_out_and_decorated_digits(session_factory, clinic, channel, store):
    _send(channel, store, session_factory, "Hi")
    assert _send(channel, store, session_factory, "four") == medicines.EMPTY_TEXT
    assert _send(channel, store, session_factory, " 5. ") == menu.STUB_REPLIES["5"]


def test_two_step_reception_flow_proves_fsm(session_factory, clinic, channel, store):
    """State must survive across separate handle_message calls."""
    _send(channel, store, session_factory, "Hi")                    # → main_menu
    prompt = _send(channel, store, session_factory, "6")            # → awaiting…
    assert prompt == menu.RECEPTION_PROMPT

    ack = _send(channel, store, session_factory,
                "Please ask the doctor to call me", message_id="SM99")
    assert ack == menu.RECEPTION_ACK

    with session_factory() as session:
        [event] = audit.list_events(
            session, clinic_id=clinic.id, event_type="reception_handoff_requested"
        )
        # Id only — the free-text body must NOT be in the audit payload.
        assert event.payload == {"message_id": "SM99"}

    # Back in main_menu: digits route again.
    assert _send(channel, store, session_factory, "4") == medicines.EMPTY_TEXT


def test_unmatched_input_gets_fallback_not_crash(session_factory, clinic, channel, store):
    _send(channel, store, session_factory, "Hi")
    reply = _send(channel, store, session_factory, "banana banana")
    assert menu.FALLBACK_TEXT in reply
    assert "6. Talk to reception" in reply   # menu buttons attached
    # Conversation still usable afterwards.
    assert _send(channel, store, session_factory, "5") == menu.STUB_REPLIES["5"]


def test_help_reshows_menu(session_factory, clinic, channel, store):
    _send(channel, store, session_factory, "Hi")
    reply = _send(channel, store, session_factory, "help")
    assert "1. Book appointment" in reply


def test_expired_state_regreets(session_factory, clinic, channel):
    clock = {"t": 0.0}
    store = InMemoryConversationStore(ttl_seconds=100, now=lambda: clock["t"])

    _send(channel, store, session_factory, "Hi")
    clock["t"] = 50.0
    assert _send(channel, store, session_factory, "4") == medicines.EMPTY_TEXT

    clock["t"] = 200.0  # past the (refreshed) TTL → state gone
    reply = _send(channel, store, session_factory, "4")
    assert "Welcome back" in reply           # re-greeted with the menu
    assert "1. Book appointment" in reply


def test_tapped_option_routes_like_typed_digit(session_factory, clinic, channel, store):
    """A tapped list row/button arrives as interactive_id — it must hit the
    exact same routing as a typed digit (Session 9)."""
    _send(channel, store, session_factory, "Hi")                    # → main_menu
    handle_message(
        channel,
        # Body is the tapped row's *title*, not a digit — id must win.
        make_inbound("Medicine reminders", interactive_id="4"),
        session_factory=session_factory,
        store=store,
    )
    assert channel.sent[-1].as_plain_text() == medicines.EMPTY_TEXT


def test_menu_carries_tappable_options(session_factory, clinic, channel, store):
    _send(channel, store, session_factory, "Hi")
    sent = channel.sent[-1]
    assert [o.id for o in sent.options] == ["1", "2", "3", "4", "5", "6"]
    assert all(len(o.title) <= 24 for o in sent.options)   # WhatsApp row limit


def test_unknown_state_self_heals(session_factory, clinic, channel, store):
    from app.conversation import ConversationState

    _send(channel, store, session_factory, "Hi")
    # Simulate a state written by an older/newer deploy.
    from tests.conftest import CLINIC_NUMBER, PATIENT_PHONE  # noqa: F401
    store.set(clinic.id, PATIENT_PHONE, ConversationState("no_such_state"))
    reply = _send(channel, store, session_factory, "4")
    assert "1. Book appointment" in reply       # menu re-shown
    assert _send(channel, store, session_factory, "4") == medicines.EMPTY_TEXT
