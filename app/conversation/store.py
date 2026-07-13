"""Conversation state (Session 3).

WhatsApp is stateless per message, so multi-step flows (booking, reschedule,
"type your message for reception") need explicit state between messages:

    {"state": "main_menu", "context": {...}}

keyed by (clinic_id, phone) and expiring after CONVERSATION_TTL_HOURS so
abandoned conversations don't linger (expired state = the patient is simply
re-greeted with the menu).

Two implementations behind one interface:
- RedisConversationStore — the real one; safe across workers/processes.
- InMemoryConversationStore — single-process only, for dev machines without
  Redis and for unit tests. Selected via CONVERSATION_STORE=memory.

State is throwaway navigation position, NOT patient data: losing it is a
UX hiccup (menu re-shown), never data loss. Anything that matters
(patients, consent, appointments) lives in Postgres.
"""
import json
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable

import redis

from app.config import settings


@dataclass
class ConversationState:
    state: str
    context: dict[str, Any] = field(default_factory=dict)


def _key(clinic_id: uuid.UUID, phone_e164: str) -> str:
    return f"conv:{clinic_id}:{phone_e164}"


class ConversationStore(ABC):
    @abstractmethod
    def get(self, clinic_id: uuid.UUID, phone_e164: str) -> ConversationState | None:
        """Current state, or None if absent/expired."""

    @abstractmethod
    def set(
        self, clinic_id: uuid.UUID, phone_e164: str, state: ConversationState
    ) -> None:
        """Upsert state and reset the TTL (every message keeps it alive)."""

    @abstractmethod
    def clear(self, clinic_id: uuid.UUID, phone_e164: str) -> None: ...


class RedisConversationStore(ConversationStore):
    def __init__(self, client: redis.Redis, *, ttl_seconds: int | None = None):
        self._redis = client
        self._ttl = ttl_seconds or settings.conversation_ttl_hours * 3600

    def get(self, clinic_id: uuid.UUID, phone_e164: str) -> ConversationState | None:
        raw = self._redis.get(_key(clinic_id, phone_e164))
        if raw is None:
            return None
        data = json.loads(raw)
        return ConversationState(state=data["state"], context=data.get("context", {}))

    def set(
        self, clinic_id: uuid.UUID, phone_e164: str, state: ConversationState
    ) -> None:
        payload = json.dumps({"state": state.state, "context": state.context})
        self._redis.set(_key(clinic_id, phone_e164), payload, ex=self._ttl)

    def clear(self, clinic_id: uuid.UUID, phone_e164: str) -> None:
        self._redis.delete(_key(clinic_id, phone_e164))


class InMemoryConversationStore(ConversationStore):
    """Process-local fallback with the same TTL semantics. Fine for a
    single-worker dev run and tests; never for multi-worker deployments."""

    def __init__(
        self,
        *,
        ttl_seconds: int | None = None,
        now: Callable[[], float] = time.monotonic,
    ):
        self._ttl = ttl_seconds or settings.conversation_ttl_hours * 3600
        self._now = now
        self._data: dict[str, tuple[float, ConversationState]] = {}

    def get(self, clinic_id: uuid.UUID, phone_e164: str) -> ConversationState | None:
        entry = self._data.get(_key(clinic_id, phone_e164))
        if entry is None:
            return None
        expires_at, state = entry
        if self._now() >= expires_at:
            del self._data[_key(clinic_id, phone_e164)]
            return None
        return state

    def set(
        self, clinic_id: uuid.UUID, phone_e164: str, state: ConversationState
    ) -> None:
        self._data[_key(clinic_id, phone_e164)] = (self._now() + self._ttl, state)

    def clear(self, clinic_id: uuid.UUID, phone_e164: str) -> None:
        self._data.pop(_key(clinic_id, phone_e164), None)


@lru_cache
def get_conversation_store() -> ConversationStore:
    kind = settings.conversation_store.lower()
    if kind == "redis":
        return RedisConversationStore(redis.Redis.from_url(settings.redis_url))
    if kind == "memory":
        return InMemoryConversationStore()
    raise ValueError(f"Unknown CONVERSATION_STORE: {settings.conversation_store!r}")
