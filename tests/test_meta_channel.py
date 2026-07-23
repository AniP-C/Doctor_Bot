"""Tests for the Meta (WhatsApp Cloud API) adapter boundary.

We cover the seam that swapped from Twilio: parsing Meta's nested JSON webhook,
rendering interactive payloads, the outbound send shapes, and webhook auth
(GET challenge + HMAC signature). Sending hits the network, so _post is
monkeypatched — we assert the exact Graph payload we would send.
"""
import hashlib
import hmac
import json

import pytest

from app.channels.base import ChannelSendError, InboundMessage, Option, OutboundMessage
from app.channels.meta_channel import (
    MetaCloudChannel,
    build_interactive,
    shape_for,
    _to_e164,
    _strip_plus,
)

CLINIC_DISPLAY = "14155238886"   # Meta metadata.display_phone_number (no "+")
PATIENT_WA_ID = "919812345678"


def _channel(**kw) -> MetaCloudChannel:
    return MetaCloudChannel(
        access_token="tok",
        phone_number_id="PNID123",
        app_secret="secret",
        verify_token="verify-me",
        **kw,
    )


def _capture(channel: MetaCloudChannel) -> list[dict]:
    """Swap the network POST for an in-memory capture; return the sink list."""
    sent: list[dict] = []

    def fake_post(body: dict) -> str:
        sent.append(body)
        return f"wamid.FAKE{len(sent)}"

    channel._post = fake_post  # type: ignore[assignment]
    return sent


def _webhook(message: dict) -> dict:
    """Wrap a single Meta message in the full webhook envelope."""
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": CLINIC_DISPLAY,
                                "phone_number_id": "PNID123",
                            },
                            "contacts": [
                                {"profile": {"name": "Asha"}, "wa_id": PATIENT_WA_ID}
                            ],
                            "messages": [message],
                        },
                    }
                ],
            }
        ],
    }


# --- address normalization ---------------------------------------------------

def test_strip_plus_and_normalize():
    assert _strip_plus("+919812345678") == "919812345678"
    assert _to_e164("919812345678") == "+919812345678"
    assert _to_e164("+919812345678") == "+919812345678"
    # Meta's display_phone_number can be formatted — normalize to +digits.
    assert _to_e164("+1 555-146-5426") == "+15551465426"
    assert _to_e164("") == ""


# --- inbound parsing ---------------------------------------------------------

def test_parse_inbound_text():
    ch = _channel()
    [msg] = ch.messages_from_webhook(
        _webhook(
            {
                "from": PATIENT_WA_ID,
                "id": "wamid.ABC",
                "timestamp": "1690000000",
                "type": "text",
                "text": {"body": "  Hi Dr Mehra  "},
            }
        )
    )
    assert isinstance(msg, InboundMessage)
    assert msg.channel == "meta"
    assert msg.sender == "+919812345678"
    assert msg.recipient == "+14155238886"     # resolves the tenant (Session 2)
    assert msg.text == "Hi Dr Mehra"           # trimmed
    assert msg.message_id == "wamid.ABC"
    assert msg.media_urls == []
    assert msg.interactive_id is None


def test_parse_inbound_interactive_replies():
    """Tapped reply buttons (button_reply) and list rows (list_reply) both
    surface as interactive_id — the menu digit we sent."""
    ch = _channel()
    [button] = ch.messages_from_webhook(
        _webhook(
            {
                "from": PATIENT_WA_ID,
                "id": "wamid.1",
                "type": "interactive",
                "interactive": {
                    "type": "button_reply",
                    "button_reply": {"id": "1", "title": "Yes"},
                },
            }
        )
    )
    assert button.interactive_id == "1"
    assert button.text == "Yes"

    [row] = ch.messages_from_webhook(
        _webhook(
            {
                "from": PATIENT_WA_ID,
                "id": "wamid.2",
                "type": "interactive",
                "interactive": {
                    "type": "list_reply",
                    "list_reply": {"id": "2", "title": "Timings & address"},
                },
            }
        )
    )
    assert row.interactive_id == "2"

    [typed] = ch.messages_from_webhook(
        _webhook({"from": PATIENT_WA_ID, "id": "w3", "type": "text", "text": {"body": "2"}})
    )
    assert typed.interactive_id is None


def test_parse_inbound_media_surfaces_id():
    ch = _channel()
    [msg] = ch.messages_from_webhook(
        _webhook(
            {
                "from": PATIENT_WA_ID,
                "id": "wamid.M",
                "type": "document",
                "document": {"id": "MEDIA987", "mime_type": "application/pdf",
                             "caption": "my report"},
            }
        )
    )
    assert msg.media_urls == ["MEDIA987"]
    assert msg.text == "my report"


def test_webhook_ignores_status_receipts():
    """Delivery/read receipts arrive with `statuses`, no `messages` — skipped."""
    ch = _channel()
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "metadata": {"display_phone_number": CLINIC_DISPLAY},
                            "statuses": [{"id": "wamid.X", "status": "delivered"}],
                        }
                    }
                ]
            }
        ],
    }
    assert ch.messages_from_webhook(payload) == []


def test_webhook_batches_multiple_messages():
    ch = _channel()
    payload = _webhook({"from": PATIENT_WA_ID, "id": "a", "type": "text",
                        "text": {"body": "first"}})
    payload["entry"][0]["changes"][0]["value"]["messages"].append(
        {"from": PATIENT_WA_ID, "id": "b", "type": "text", "text": {"body": "second"}}
    )
    msgs = ch.messages_from_webhook(payload)
    assert [m.text for m in msgs] == ["first", "second"]


# --- interactive shapes ------------------------------------------------------

def test_interactive_shapes():
    yes_no = [Option("1", "Yes"), Option("2", "No, pick another")]
    menu6 = [Option(str(i), f"Item {i}", "desc") for i in range(1, 7)]
    slots7 = [Option(str(i), f"Slot {i}") for i in range(1, 7)] + [Option("0", "Back")]

    assert shape_for(yes_no) == ("button", 2, False)
    assert shape_for(menu6) == ("list", 6, True)
    assert shape_for(slots7) == ("list", 7, False)
    assert shape_for([Option(str(i), "x") for i in range(11)]) is None  # > 10
    assert shape_for([]) is None


def test_build_interactive_buttons_truncates_titles():
    opts = [Option("1", "A" * 40), Option("2", "Book")]
    obj = build_interactive("Pick:", opts, ("button", 2, False))
    assert obj["type"] == "button"
    assert obj["body"]["text"] == "Pick:"
    buttons = obj["action"]["buttons"]
    assert buttons[0]["reply"] == {"id": "1", "title": "A" * 20}   # 20-char cap
    assert buttons[1]["reply"] == {"id": "2", "title": "Book"}


def test_build_interactive_list_omits_empty_descriptions():
    # has_desc True because one option carries a description; the other must
    # NOT emit an empty "description" (Meta 400s on present-but-empty).
    opts = [Option("1", "With desc", "d" * 100), Option("2", "No desc")]
    obj = build_interactive("Menu", opts, ("list", 2, True))
    rows = obj["action"]["sections"][0]["rows"]
    assert rows[0] == {"id": "1", "title": "With desc", "description": "d" * 72}
    assert rows[1] == {"id": "2", "title": "No desc"}   # no description key
    assert obj["action"]["button"] == "Choose an option"


# --- outbound send -----------------------------------------------------------

def test_send_text():
    ch = _channel()
    sent = _capture(ch)
    sid = ch.send(OutboundMessage(to="+919812345678", text="Hello"))
    assert sid == "wamid.FAKE1"
    assert sent == [
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": "919812345678",
            "type": "text",
            "text": {"preview_url": False, "body": "Hello"},
        }
    ]


def test_send_template_no_params():
    """A fixed-copy template (no {{1}}..) omits `components` entirely — Meta
    rejects an empty components array/object for a template with no
    placeholders."""
    ch = _channel()
    sent = _capture(ch)
    sid = ch.send(
        OutboundMessage(
            to="+919812345678", text="",
            template_name="portal_report_alert", template_language="en_US",
        )
    )
    assert sid == "wamid.FAKE1"
    assert sent == [
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": "919812345678",
            "type": "template",
            "template": {
                "name": "portal_report_alert",
                "language": {"code": "en_US"},
            },
        }
    ]


def test_send_template_with_body_params():
    ch = _channel()
    sent = _capture(ch)
    ch.send(
        OutboundMessage(
            to="+919812345678", text="",
            template_name="portal_report_alert", template_language="en_US",
            template_body_params=["Mehra Eye Clinic"],
        )
    )
    assert sent[0]["template"]["components"] == [
        {"type": "body", "parameters": [{"type": "text", "text": "Mehra Eye Clinic"}]}
    ]


def test_send_template_takes_priority_over_options_and_media():
    """template_name always wins — no interactive/media/text fallback for a
    template send (unlike ordinary sends, a template failure must surface,
    not silently swap to a free-form send WhatsApp will reject anyway)."""
    ch = _channel()
    sent = _capture(ch)
    ch.send(
        OutboundMessage(
            to="+919812345678", text="ignored",
            options=[Option("1", "Book")],
            media_urls=["https://example.com/r.pdf"],
            template_name="portal_report_alert",
        )
    )
    assert sent[0]["type"] == "template"


def test_send_interactive_button():
    ch = _channel()
    sent = _capture(ch)
    ch.send(
        OutboundMessage(
            to="+919812345678",
            text="What would you like?",
            options=[Option("1", "Book"), Option("2", "Timings")],
        )
    )
    assert sent[0]["type"] == "interactive"
    assert sent[0]["interactive"]["type"] == "button"
    assert sent[0]["to"] == "919812345678"


def test_send_falls_back_to_text_when_interactive_off():
    ch = _channel(interactive=False)
    sent = _capture(ch)
    ch.send(
        OutboundMessage(
            to="+919812345678",
            text="What would you like to do?",
            options=[Option("1", "Book appointment"), Option("2", "Timings")],
        )
    )
    body = sent[0]["text"]["body"]
    assert sent[0]["type"] == "text"
    assert "1. Book appointment" in body
    assert "Reply with a number." in body


def test_send_falls_back_to_text_when_interactive_raises():
    """A Graph hiccup on the interactive send must not surface to the patient —
    we retry as numbered text."""
    ch = _channel()
    calls: list[dict] = []

    def flaky_post(body: dict) -> str:
        calls.append(body)
        if body["type"] == "interactive":
            raise RuntimeError("graph 500")
        return "wamid.OK"

    ch._post = flaky_post  # type: ignore[assignment]
    sid = ch.send(
        OutboundMessage(
            to="+919812345678",
            text="Menu",
            options=[Option("1", "Book"), Option("2", "Timings")],
        )
    )
    assert sid == "wamid.OK"
    assert [c["type"] for c in calls] == ["interactive", "text"]


def test_send_media_uses_caption_and_document_type():
    ch = _channel()
    sent = _capture(ch)
    ch.send(
        OutboundMessage(
            to="+919812345678",
            text="Here is your report",
            media_urls=["https://example.com/report.pdf"],
        )
    )
    assert sent[0]["type"] == "document"
    assert sent[0]["document"] == {
        "link": "https://example.com/report.pdf",
        "caption": "Here is your report",
    }


# --- webhook auth ------------------------------------------------------------

def test_verify_challenge():
    ch = _channel()
    assert ch.verify_challenge("subscribe", "verify-me", "12345") == "12345"
    assert ch.verify_challenge("subscribe", "wrong", "12345") is None
    assert ch.verify_challenge("unsubscribe", "verify-me", "12345") is None


def test_verify_payload_signature():
    ch = _channel()   # app_secret="secret"
    body = json.dumps({"hello": "world"}).encode()
    good = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert ch.verify_payload_signature(body, good) is True
    assert ch.verify_payload_signature(body, "sha256=deadbeef") is False
    assert ch.verify_payload_signature(body, "garbage") is False


def test_signature_skipped_without_app_secret():
    ch = MetaCloudChannel("tok", "PNID", app_secret="", verify_token="v")
    # No secret configured → cannot verify, allow through (dev only).
    assert ch.verify_payload_signature(b"{}", "sha256=whatever") is True


# --- send error surfacing ----------------------------------------------------

class _FakeResp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class _FakeHttp:
    """Stand-in for httpx.Client used as a context manager, returning a canned
    response for .post()."""
    def __init__(self, resp):
        self._resp = resp

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, *a, **k):
        return self._resp


def _patch_http(monkeypatch, resp):
    import app.channels.meta_channel as mc
    monkeypatch.setattr(mc.httpx, "Client", lambda *a, **k: _FakeHttp(resp))


def test_post_raises_channel_send_error_with_code(monkeypatch):
    ch = _channel()
    resp = _FakeResp(400, {"error": {"code": 100, "message": "Invalid parameter",
                                     "error_data": {"details": "bad recipient"}}})
    _patch_http(monkeypatch, resp)
    with pytest.raises(ChannelSendError) as ei:
        ch._send_text("+919812345678", "hi")
    assert ei.value.code == 100
    assert ei.value.needs_template is False
    assert "bad recipient" in str(ei.value)


def test_post_flags_needs_template_on_window_error(monkeypatch):
    ch = _channel()
    resp = _FakeResp(400, {"error": {"code": 131047,
                                     "message": "Re-engagement message"}})
    _patch_http(monkeypatch, resp)
    with pytest.raises(ChannelSendError) as ei:
        ch._send_text("+919812345678", "hi")
    assert ei.value.needs_template is True


def test_success_returns_message_id(monkeypatch):
    ch = _channel()
    resp = _FakeResp(200, {"messages": [{"id": "wamid.OK"}]})
    _patch_http(monkeypatch, resp)
    assert ch._send_text("+919812345678", "hi") == "wamid.OK"
