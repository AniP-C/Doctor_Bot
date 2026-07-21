"""Conversation state (Session 3; simplified in Session 9).

WhatsApp is stateless per message, so multi-step flows (booking, reschedule,
"type your message for reception") need explicit state between messages:

    {"state": "main_menu", "context": {...}}

keyed by (clinic_id, phone) and expiring after CONVERSATION_TTL_HOURS so
abandoned conversations don't linger (expired state = the patient is simply
re-greeted with the menu).

ADR (Session 9): in-memory only. Redis was removed on purpose — the target
scale (tens of clinics, one uvicorn worker) doesn't need it, and one less
service means one less thing to install, run, and debug. State is throwaway
navigation position, NOT patient data: losing it on a restart is a UX hiccup
(menu re-shown), never data loss. Anything that matters (patients, consent,
appointments) lives in the database. If the app ever genuinely needs
multiple worker processes, reintroduce a shared store behind this same
interface.
"""
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable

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


class InMemoryConversationStore(ConversationStore):
    """Process-local store with TTL semantics. Correct for the single-worker
    deployment this app targets; a multi-worker deployment would need a
    shared implementation behind the same interface."""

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
    return InMemoryConversationStore()
