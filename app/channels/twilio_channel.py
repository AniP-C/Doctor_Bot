"""Twilio adapter: implements MessagingChannel against the Twilio WhatsApp API.

Twilio addresses look like "whatsapp:+E164". We strip that prefix on the way in
and add it on the way out, so the rest of the app only ever deals with plain
E.164 numbers.
"""
from twilio.rest import Client
from twilio.request_validator import RequestValidator

from app.channels.base import InboundMessage, MessagingChannel, OutboundMessage

WHATSAPP_PREFIX = "whatsapp:"


def _strip_prefix(addr: str) -> str:
    return addr[len(WHATSAPP_PREFIX):] if addr.startswith(WHATSAPP_PREFIX) else addr


def _add_prefix(addr: str) -> str:
    return addr if addr.startswith(WHATSAPP_PREFIX) else WHATSAPP_PREFIX + addr


class TwilioChannel(MessagingChannel):
    name = "twilio"

    def __init__(self, account_sid: str, auth_token: str, from_number: str):
        self._from = _add_prefix(from_number)
        self._client = Client(account_sid, auth_token)
        self._validator = RequestValidator(auth_token)

    def parse_inbound(self, payload: dict) -> InboundMessage:
        num_media = int(payload.get("NumMedia", "0") or "0")
        media_urls = [
            payload[f"MediaUrl{i}"]
            for i in range(num_media)
            if payload.get(f"MediaUrl{i}")
        ]
        return InboundMessage(
            channel=self.name,
            sender=_strip_prefix(payload.get("From", "")),
            text=(payload.get("Body") or "").strip(),
            message_id=payload.get("MessageSid", ""),
            recipient=_strip_prefix(payload.get("To", "")),
            media_urls=media_urls,
            raw=payload,
        )

    def send(self, message: OutboundMessage) -> str:
        sent = self._client.messages.create(
            from_=self._from,
            to=_add_prefix(message.to),
            body=message.text,
        )
        return sent.sid

    def verify_signature(self, *, url: str, params: dict, signature: str) -> bool:
        return self._validator.validate(url, params, signature)
