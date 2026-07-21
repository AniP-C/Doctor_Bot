"""The intent-classification seam (Session 5).

Mirrors the channel-adapter pattern: the router only ever talks to
IntentClassifier, so the v2 LLM classifier drops in behind the same
interface without touching routing logic. v1 is deliberately rule-based —
deterministic, free, instant, and safe for a health product (the master
plan keeps any LLM behind its own guarded service boundary, never raw in
the chat path).
"""
import enum
from abc import ABC, abstractmethod


class Intent(str, enum.Enum):
    GREETING = "greeting"    # standalone hi/hello/namaste
    TIMINGS = "timings"      # timings + address + location → menu item 2 data
    SERVICES = "services"    # → menu item 3 data
    THANKS = "thanks"        # thanks / bye — polite close
    RECEPTION = "reception"  # wants a human → menu item 6 flow
    BOOKING = "booking"      # wants an appointment → menu item 1 flow (Session 9)


class IntentClassifier(ABC):
    @abstractmethod
    def classify(self, text: str) -> Intent | None:
        """Best-effort intent for free text; None = unmatched (the caller
        logs it for review and sends the fallback reply)."""
