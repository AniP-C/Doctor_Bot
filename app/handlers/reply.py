"""What a handler hands back to the router (Session 9).

Handlers may return a plain string (simple text reply) or a Reply carrying
tappable options. The router turns either into an OutboundMessage; the
channel adapter decides how options are rendered (native WhatsApp buttons/
list, or the numbered-text fallback).
"""
from dataclasses import dataclass, field

from app.channels.base import Option


@dataclass
class Reply:
    text: str
    options: list[Option] = field(default_factory=list)
