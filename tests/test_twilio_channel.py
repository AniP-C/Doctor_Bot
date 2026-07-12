"""Tests for the adapter boundary.

We test parsing (no network) because that's the seam we'll swap when moving to
Meta. Constructing TwilioChannel doesn't hit the network; sending would, so we
don't test send() here.
"""
from app.channels.base import InboundMessage
from app.channels.twilio_channel import TwilioChannel, _add_prefix, _strip_prefix


def _channel() -> TwilioChannel:
    return TwilioChannel("AC_test", "token_test", "whatsapp:+14155238886")


def test_strip_and_add_prefix():
    assert _strip_prefix("whatsapp:+919812345678") == "+919812345678"
    assert _add_prefix("+919812345678") == "whatsapp:+919812345678"
    assert _add_prefix("whatsapp:+919812345678") == "whatsapp:+919812345678"


def test_parse_inbound_text():
    ch = _channel()
    payload = {
        "From": "whatsapp:+919812345678",
        "To": "whatsapp:+14155238886",
        "Body": "  Hi Dr Mehra  ",
        "MessageSid": "SM123",
        "NumMedia": "0",
    }
    msg = ch.parse_inbound(payload)
    assert isinstance(msg, InboundMessage)
    assert msg.channel == "twilio"
    assert msg.sender == "+919812345678"
    assert msg.recipient == "+14155238886"     # resolves the tenant (Session 2)
    assert msg.text == "Hi Dr Mehra"          # trimmed
    assert msg.message_id == "SM123"
    assert msg.media_urls == []


def test_parse_inbound_media():
    ch = _channel()
    payload = {
        "From": "whatsapp:+919812345678",
        "To": "whatsapp:+14155238886",
        "Body": "",
        "MessageSid": "SM456",
        "NumMedia": "1",
        "MediaUrl0": "https://api.twilio.com/media/abc",
        "MediaContentType0": "image/jpeg",
    }
    msg = ch.parse_inbound(payload)
    assert msg.media_urls == ["https://api.twilio.com/media/abc"]
    assert msg.text == ""
    assert msg.recipient == "+14155238886"
