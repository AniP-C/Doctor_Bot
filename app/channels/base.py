"""The one boundary that keeps the Twilio -> Meta migration a config swap.

Business logic (handlers, reminders, booking, etc.) depends ONLY on the
MessagingChannel interface and the neutral message models below. It never
imports Twilio or Meta types directly. Swapping providers = swap the adapter.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class InboundMessage:
    """A provider-neutral inbound message.

    Every adapter normalizes its raw webhook payload into this shape, so the
    rest of the app never sees Twilio- or Meta-specific fields.
    """
    channel: str                                  # "twilio" | "meta"
    sender: str                                   # E.164, no channel prefix (e.g. "+919812345678")
    text: str                                     # body (may be "" for media-only messages)
    message_id: str                               # provider's message id
    # The clinic-side number the patient wrote TO (E.164, no prefix). One
    # dedicated number per clinic, so this is what resolves the tenant.
    # Twilio: the `To` field; Meta: the receiving number's display number.
    recipient: str = ""
    media_urls: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)       # original payload, kept for debugging


@dataclass
class OutboundMessage:
    """A provider-neutral outbound message."""
    to: str                                       # E.164, no channel prefix
    text: str


class MessagingChannel(ABC):
    """Abstract WhatsApp channel. Implement one subclass per provider."""

    name: str = "base"

    @abstractmethod
    def parse_inbound(self, payload: dict) -> InboundMessage:
        """Normalize a raw provider webhook payload into an InboundMessage."""
        ...

    @abstractmethod
    def send(self, message: OutboundMessage) -> str:
        """Send a message. Returns the provider's message id.

        This is what reminders, follow-ups and report-ready pings will call,
        not just direct replies — so it lives on the interface from day one.
        """
        ...

    def verify_signature(self, *, url: str, params: dict, signature: str) -> bool:
        """Verify an inbound webhook is authentic. Override per provider.

        Default allows everything; real adapters must override this.
        """
        return True
