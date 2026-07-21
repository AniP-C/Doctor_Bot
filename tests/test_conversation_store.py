"""ConversationStore contract tests (in-memory only since Session 9)."""
import uuid

from app.conversation import ConversationState, InMemoryConversationStore

CLINIC = uuid.uuid4()
PHONE = "+919812345678"


def test_in_memory_roundtrip_and_clear():
    store = InMemoryConversationStore(ttl_seconds=100)
    assert store.get(CLINIC, PHONE) is None

    store.set(CLINIC, PHONE, ConversationState("main_menu", {"page": 2}))
    state = store.get(CLINIC, PHONE)
    assert state.state == "main_menu"
    assert state.context == {"page": 2}

    store.clear(CLINIC, PHONE)
    assert store.get(CLINIC, PHONE) is None


def test_in_memory_ttl_expiry():
    clock = {"t": 0.0}
    store = InMemoryConversationStore(ttl_seconds=100, now=lambda: clock["t"])
    store.set(CLINIC, PHONE, ConversationState("main_menu"))

    clock["t"] = 99.0
    assert store.get(CLINIC, PHONE) is not None
    clock["t"] = 100.0
    assert store.get(CLINIC, PHONE) is None


def test_in_memory_ttl_refreshes_on_set():
    clock = {"t": 0.0}
    store = InMemoryConversationStore(ttl_seconds=100, now=lambda: clock["t"])
    store.set(CLINIC, PHONE, ConversationState("main_menu"))

    clock["t"] = 99.0
    store.set(CLINIC, PHONE, ConversationState("booking_confirm"))
    clock["t"] = 150.0                        # would have expired without refresh
    assert store.get(CLINIC, PHONE).state == "booking_confirm"


def test_in_memory_keys_are_clinic_scoped():
    store = InMemoryConversationStore(ttl_seconds=100)
    other_clinic = uuid.uuid4()
    store.set(CLINIC, PHONE, ConversationState("main_menu"))
    assert store.get(other_clinic, PHONE) is None
