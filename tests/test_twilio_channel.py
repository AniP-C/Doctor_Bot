"""Tests for the adapter boundary.

We test parsing (no network) because that's the seam we'll swap when moving to
Meta. Constructing TwilioChannel doesn't hit the network; sending would, so we
don't test send() here — except the template guard below, which raises before
any network call.
"""
import pytest

from app.channels.base import ChannelSendError, InboundMessage, OutboundMessage
from app.channels.twilio_channel import TwilioChannel, _add_prefix, _strip_prefix


def _channel() -> TwilioChannel:
    return TwilioChannel("AC_test", "token_test", "whatsapp:+14155238886")


def test_send_template_fails_loud_not_silently_wrong():
    """No Twilio Content API template support yet — a template send must
    raise, never silently fall through to a free-form send that would
    deliver the wrong (or no) content to a closed-window patient."""
    ch = _channel()
    with pytest.raises(ChannelSendError):
        ch.send(OutboundMessage(to="+919812345678", text="", template_name="portal_report_alert"))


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


def test_parse_inbound_interactive_replies():
    """Tapped quick-reply buttons (ButtonPayload) and list rows (ListId)
    both surface as interactive_id (Session 9)."""
    ch = _channel()
    base = {
        "From": "whatsapp:+919812345678",
        "To": "whatsapp:+14155238886",
        "MessageSid": "SM1",
        "NumMedia": "0",
    }
    tapped_button = ch.parse_inbound(
        {**base, "Body": "Yes", "ButtonText": "Yes", "ButtonPayload": "1"}
    )
    assert tapped_button.interactive_id == "1"
    assert tapped_button.text == "Yes"

    tapped_row = ch.parse_inbound(
        {**base, "Body": "Timings & address", "ListId": "2", "ListTitle": "Timings & address"}
    )
    assert tapped_row.interactive_id == "2"

    typed = ch.parse_inbound({**base, "Body": "2"})
    assert typed.interactive_id is None


def test_interactive_shapes_and_payloads():
    from app.channels.base import Option
    from app.channels.twilio_channel import (
        build_content_payload,
        content_variables,
        friendly_name,
        shape_for,
    )

    yes_no = [Option("1", "Yes"), Option("2", "No, pick another")]
    menu6 = [Option(str(i), f"Item {i}", "desc") for i in range(1, 7)]
    slots7 = [Option(str(i), f"Slot {i}") for i in range(1, 7)] + [Option("0", "Back to menu")]

    assert shape_for(yes_no) == ("quick", 2, False)
    assert shape_for(menu6) == ("list", 6, True)
    assert shape_for(slots7) == ("list", 7, False)
    assert shape_for([Option(str(i), "x") for i in range(11)]) is None  # > 10
    assert shape_for([]) is None

    # One generic template per shape; message content arrives via variables.
    payload = build_content_payload(("list", 6, True))
    assert payload["friendly_name"] == friendly_name(("list", 6, True))
    picker = payload["types"]["twilio/list-picker"]
    assert picker["body"] == "{{body}}"
    assert picker["items"][0] == {
        "id": "{{i_1}}", "item": "{{t_1}}", "description": "{{d_1}}"
    }
    assert payload["types"]["twilio/text"]["body"] == "{{body}}"  # provider fallback

    quick = build_content_payload(("quick", 2, False))["types"]["twilio/quick-reply"]
    assert quick["actions"][1] == {"type": "QUICK_REPLY", "title": "{{t_2}}", "id": "{{i_2}}"}

    values = content_variables("Pick a slot:", slots7, ("list", 7, False))
    assert values["body"] == "Pick a slot:"
    assert values["i_7"] == "0" and values["t_7"] == "Back to menu"

    # Titles are truncated to WhatsApp's limits, never rejected.
    long = [Option("1", "A" * 40), Option("2", "B" * 40)]
    assert len(content_variables("q", long, ("quick", 2, False))["t_1"]) == 20


def test_send_falls_back_to_numbered_text_when_interactive_off():
    from app.channels.base import Option, OutboundMessage

    ch = TwilioChannel("AC_test", "token_test", "whatsapp:+14155238886", interactive=False)

    captured = {}

    class FakeMessages:
        def create(self, **kwargs):
            captured.update(kwargs)
            return type("Sent", (), {"sid": "SMfake"})()

    ch._client = type("FakeClient", (), {"messages": FakeMessages()})()
    sid = ch.send(
        OutboundMessage(
            to="+919812345678",
            text="What would you like to do?",
            options=[Option("1", "Book appointment"), Option("2", "Timings")],
        )
    )
    assert sid == "SMfake"
    assert "1. Book appointment" in captured["body"]
    assert "Reply with a number." in captured["body"]
    assert captured["to"] == "whatsapp:+919812345678"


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
