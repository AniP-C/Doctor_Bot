"""ConversationStore implementations: same contract, two backends."""
import uuid

import fakeredis

from app.conversation import (
    ConversationState,
    InMemoryConversationStore,
    RedisConversationStore,
)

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


def test_in_memory_keys_are_clinic_scoped():
    store = InMemoryConversationStore(ttl_seconds=100)
    other_clinic = uuid.uuid4()
    store.set(CLINIC, PHONE, ConversationState("main_menu"))
    assert store.get(other_clinic, PHONE) is None


def test_redis_roundtrip_sets_ttl():
    client = fakeredis.FakeRedis()
    store = RedisConversationStore(client, ttl_seconds=3600)

    assert store.get(CLINIC, PHONE) is None
    store.set(CLINIC, PHONE, ConversationState("awaiting_reception_message"))

    state = store.get(CLINIC, PHONE)
    assert state.state == "awaiting_reception_message"
    assert state.context == {}

    [key] = client.keys()
    ttl = client.ttl(key)
    assert 0 < ttl <= 3600                    # abandoned conversations expire

    # set() refreshes the TTL on every message.
    client.expire(key, 10)
    store.set(CLINIC, PHONE, ConversationState("main_menu"))
    assert client.ttl(key) > 10

    store.clear(CLINIC, PHONE)
    assert store.get(CLINIC, PHONE) is None
