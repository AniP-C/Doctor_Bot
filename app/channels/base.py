"""The one boundary that keeps the Twilio -> Meta migration a config swap.

Business logic (handlers, reminders, booking, etc.) depends ONLY on the
MessagingChannel interface and the neutral message models below. It never
imports Twilio or Meta types directly. Swapping providers = swap the adapter.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class Option:
    """One tappable choice on an outbound message (Session 9).

    `id` is what routing sees when the patient taps it — always a menu
    digit ("1".."6", "0" for back) so a tap and a typed number take the
    exact same code path. WhatsApp limits: title ≤ 24 chars (list row) /
    ≤ 20 (button), description ≤ 72 chars.
    """
    id: str
    title: str
    description: str | None = None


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
    # Id of the tapped button/list row when the message is an interactive
    # reply (Session 9). None for ordinary typed messages.
    interactive_id: str | None = None
    raw: dict = field(default_factory=dict)       # original payload, kept for debugging


@dataclass
class OutboundMessage:
    """A provider-neutral outbound message."""
    to: str                                       # E.164, no channel prefix
    text: str
    # Tappable choices. Adapters render these natively (WhatsApp list /
    # quick-reply buttons) and MUST fall back to as_plain_text() when the
    # provider can't — typed numbers always work either way.
    options: list[Option] = field(default_factory=list)
    # Publicly fetchable URLs (report PDFs etc. — Session 9 staff sends).
    media_urls: list[str] = field(default_factory=list)

    def as_plain_text(self) -> str:
        """The numbered-text rendering of this message — the universal
        fallback every provider (and every test) can rely on."""
        if not self.options:
            return self.text
        lines = [self.text, ""]
        for option in self.options:
            if option.description:
                lines.append(f"{option.id}. {option.title} — {option.description}")
            else:
                lines.append(f"{option.id}. {option.title}")
        lines.append("")
        lines.append("Reply with a number.")
        return "\n".join(lines)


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
