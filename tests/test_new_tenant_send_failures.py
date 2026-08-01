"""A brand-new tenant's WhatsApp number is usually still in Meta *development
mode* right after onboarding: Meta accepts the inbound webhook but REJECTS the
outbound reply unless the recipient is whitelisted (error 131030), and also
rejects free-form sends once the 24h window closes (needs_template). These are
expected operational conditions — the inbound handler must degrade gracefully
(one clean log line, HTTP 200 back to Meta) instead of crashing with a stack
trace. Regression tests for that resilience, plus the happy path that a clinic
with its own number replies from its own channel.
"""
import hashlib
import hmac
import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.channels import factory
from app.channels.base import ChannelSendError, InboundMessage, MessagingChannel
from app.channels.factory import _meta_channel_for
from app.channels.meta_channel import MetaCloudChannel
from app.config import settings
from app.handlers.router import handle_message
from tests.conftest import CLINIC_NUMBER, PATIENT_PHONE, make_inbound


class _RaisingChannel(MessagingChannel):
    """A channel whose send() always fails with a given ChannelSendError —
    stands in for Meta rejecting a reply (dev-mode allowed-list, closed 24h
    window, etc.)."""
    name = "raising"

    def __init__(self, exc: ChannelSendError):
        self._exc = exc
        self.attempts = 0

    def parse_inbound(self, payload: dict) -> InboundMessage:  # pragma: no cover
        raise NotImplementedError

    def send(self, message):
        self.attempts += 1
        raise self._exc


@pytest.mark.parametrize(
    "exc",
    [
        ChannelSendError("Recipient phone number not in allowed list", code=131030),
        ChannelSendError("Re-engagement message", code=131047, needs_template=True),
        ChannelSendError("boom", code=500),
    ],
    ids=["dev_mode_allowed_list", "outside_24h_window", "generic_failure"],
)
def test_inbound_reply_send_failure_does_not_crash_handler(
    session_factory, clinic, exc, caplog
):
    """A rejected reply must NOT propagate out of handle_message — the webhook
    has to still return 200 so Meta doesn't hammer us with retries that will
    fail identically. Exactly one send is attempted and one warning is logged."""
    channel = _RaisingChannel(exc)
    with caplog.at_level(logging.WARNING):
        # Must not raise.
        handle_message(
            channel,
            make_inbound("hi"),
            session_factory=session_factory,
        )
    assert channel.attempts == 1
    assert any(
        "not delivered" in r.message for r in caplog.records
    ), "expected a clean 'not delivered' warning, not a stack trace"


def test_dev_mode_rejection_logs_readable_reason(session_factory, clinic, caplog):
    """The 131030 dev-mode case gets a human-readable reason an operator can
    act on (whitelist the number / take the app to production)."""
    channel = _RaisingChannel(
        ChannelSendError("Recipient phone number not in allowed list", code=131030)
    )
    with caplog.at_level(logging.WARNING):
        handle_message(channel, make_inbound("hi"), session_factory=session_factory)
    msg = "\n".join(r.message for r in caplog.records)
    assert "131030" in msg
    assert "dev mode" in msg.lower()


# --- happy path: own-number tenant replies from its own channel --------------

APP_SECRET = "global-secret"
OWN_NUMBER = "+15551443195"
OWN_DISPLAY = "15551443195"
OWN_PNID = "PNID_OWN_TENANT"
OWN_TOKEN = "own-tenant-token"
PATIENT_WA = "919812345678"


@pytest.fixture()
def meta_env(session_factory, monkeypatch):
    from app import main
    from app.main import app
    from app.handlers import router

    monkeypatch.setattr(settings, "channel_provider", "meta")
    monkeypatch.setattr(settings, "meta_app_secret", APP_SECRET)
    monkeypatch.setattr(settings, "meta_phone_number_id", "GLOBAL_PNID")
    monkeypatch.setattr(settings, "meta_access_token", "GLOBAL_TOKEN")
    monkeypatch.setattr(settings, "validate_meta_signature", True)
    monkeypatch.setattr(router, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(main, "get_session_factory", lambda: session_factory)

    factory.get_channel.cache_clear()
    _meta_channel_for.cache_clear()
    captured: list[dict] = []
    monkeypatch.setattr(
        MetaCloudChannel, "_post",
        lambda self, body: captured.append(
            {"pnid": self._phone_number_id, "token": self._token, **body}
        ) or "wamid.OUT",
    )
    try:
        yield captured
    finally:
        factory.get_channel.cache_clear()
        _meta_channel_for.cache_clear()


def _own_number_clinic(session_factory):
    from app.repositories import clinics
    with session_factory() as s:
        c = clinics.create_clinic(s, name="Own Number Clinic", whatsapp_number=OWN_NUMBER)
        clinics.set_whatsapp_config(
            s, c, meta_phone_number_id=OWN_PNID, meta_access_token=OWN_TOKEN,
        )
        s.commit()


def _sign(raw: bytes) -> str:
    return "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()


def _webhook(display: str, body: str) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {
            "metadata": {"display_phone_number": display, "phone_number_id": OWN_PNID},
            "contacts": [{"profile": {"name": "Asha"}, "wa_id": PATIENT_WA}],
            "messages": [{"from": PATIENT_WA, "id": "wamid.IN", "type": "text",
                          "text": {"body": body}}],
        }}]}],
    }


def test_new_tenant_replies_from_its_own_number(meta_env, session_factory):
    """End-to-end: a clinic with its own phone_number_id/token must reply THROUGH
    that number, not the shared default — otherwise the patient gets a reply from
    a stranger's WhatsApp (or nothing)."""
    _own_number_clinic(session_factory)
    from app.main import app
    client = TestClient(app)
    raw = json.dumps(_webhook(OWN_DISPLAY, "hi")).encode()
    r = client.post("/webhook/meta", content=raw,
                    headers={"X-Hub-Signature-256": _sign(raw)})
    assert r.status_code == 200, r.text
    assert len(meta_env) == 1
    assert meta_env[0]["pnid"] == OWN_PNID     # sent from its OWN number
    assert meta_env[0]["token"] == OWN_TOKEN
    assert meta_env[0]["to"] == PATIENT_WA


def test_provider_rejection_is_not_retried_as_plain_text(monkeypatch):
    """When the Graph API rejects an INTERACTIVE send with a ChannelSendError
    (recipient/window/dev-mode — not a format problem), the adapter must NOT
    fall back to a plain-text retry that fails identically. It should hit the
    API once and re-raise, so callers log the failure a single time."""
    from app.channels.base import Option, OutboundMessage

    ch = MetaCloudChannel(access_token="t", phone_number_id="P", interactive=True)
    calls = {"n": 0}

    def _reject(self, body):
        calls["n"] += 1
        raise ChannelSendError("not in allowed list", code=131030)

    monkeypatch.setattr(MetaCloudChannel, "_post", _reject)
    out = OutboundMessage(to="+919812345678", text="Menu",
                          options=[Option("1", "Book"), Option("2", "Timings")])
    with pytest.raises(ChannelSendError):
        ch.send(out)
    assert calls["n"] == 1, "provider rejection must not be retried as plain text"


def test_local_interactive_failure_still_falls_back_to_plain_text(monkeypatch):
    """A LOCAL interactive build failure (not a Graph rejection) must still fall
    back to plain numbered text so typed digits keep working."""
    from app.channels.base import Option, OutboundMessage

    ch = MetaCloudChannel(access_token="t", phone_number_id="P", interactive=True)
    sent: list[dict] = []
    # Interactive path raises a non-ChannelSendError; the plain-text path records.
    monkeypatch.setattr(
        MetaCloudChannel, "_send_interactive",
        lambda self, m: (_ for _ in ()).throw(ValueError("no shape")),
    )
    monkeypatch.setattr(
        MetaCloudChannel, "_post", lambda self, body: sent.append(body) or "wamid.OK"
    )
    out = OutboundMessage(to="+919812345678", text="Menu", options=[Option("1", "Book")])
    assert ch.send(out) == "wamid.OK"
    assert len(sent) == 1 and sent[0]["type"] == "text"   # fell back to plain text


def test_webhook_returns_200_even_when_reply_rejected(meta_env, session_factory, monkeypatch):
    """The whole point of the router's graceful handling: a Meta rejection of the
    reply must still leave the webhook returning 200 (Meta only retries non-2xx,
    and a retry would just fail the same way)."""
    _own_number_clinic(session_factory)

    def _reject(self, body):
        raise ChannelSendError("not in allowed list", code=131030)

    monkeypatch.setattr(MetaCloudChannel, "_post", _reject)
    from app.main import app
    client = TestClient(app)
    raw = json.dumps(_webhook(OWN_DISPLAY, "hi")).encode()
    r = client.post("/webhook/meta", content=raw,
                    headers={"X-Hub-Signature-256": _sign(raw)})
    assert r.status_code == 200, r.text
