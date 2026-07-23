"""End-to-end HTTP tests for the Meta webhook, exercising the real FastAPI
routes: the GET subscription handshake, HMAC signature enforcement on POST,
and a full inbound → tenant-resolution → routing → outbound round trip.

The only thing stubbed is the Graph network call (MetaCloudChannel._post),
captured so we can assert the outbound message the bot produced.
"""
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.channels import factory
from app.channels.meta_channel import MetaCloudChannel
from app.config import settings
from tests.conftest import CLINIC_NUMBER

APP_SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"
CLINIC_DISPLAY = "14155238886"     # == CLINIC_NUMBER without the "+"
PATIENT_WA_ID = "919812345678"


@pytest.fixture()
def sent(session_factory, monkeypatch, clinic):
    """Configure the app for the Meta channel, point the router at the test DB,
    and capture outbound Graph payloads. Yields the capture list."""
    from app.main import app
    from app.handlers import router

    monkeypatch.setattr(settings, "channel_provider", "meta")
    monkeypatch.setattr(settings, "meta_app_secret", APP_SECRET)
    monkeypatch.setattr(settings, "meta_verify_token", VERIFY_TOKEN)
    monkeypatch.setattr(settings, "meta_phone_number_id", "PNID123")
    monkeypatch.setattr(settings, "meta_access_token", "tok")
    monkeypatch.setattr(settings, "validate_meta_signature", True)
    # The webhook resolves the tenant via the router's own session factory.
    monkeypatch.setattr(router, "get_session_factory", lambda: session_factory)

    factory.get_channel.cache_clear()
    captured: list[dict] = []
    monkeypatch.setattr(
        MetaCloudChannel, "_post",
        lambda self, body: captured.append(body) or "wamid.OUT1",
    )
    try:
        yield captured
    finally:
        factory.get_channel.cache_clear()


def _sign(raw: bytes) -> str:
    return "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()


def _text_webhook(body: str) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "changes": [{
                "field": "messages",
                "value": {
                    "metadata": {"display_phone_number": CLINIC_DISPLAY,
                                 "phone_number_id": "PNID123"},
                    "contacts": [{"profile": {"name": "Asha"}, "wa_id": PATIENT_WA_ID}],
                    "messages": [{
                        "from": PATIENT_WA_ID, "id": "wamid.IN1",
                        "type": "text", "text": {"body": body},
                    }],
                },
            }],
        }],
    }


def test_get_verification_echoes_challenge(sent):
    from app.main import app
    client = TestClient(app)
    resp = client.get(
        "/webhook/meta",
        params={"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN,
                "hub.challenge": "42"},
    )
    assert resp.status_code == 200
    assert resp.text == "42"


def test_get_verification_rejects_bad_token(sent):
    from app.main import app
    client = TestClient(app)
    resp = client.get(
        "/webhook/meta",
        params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "42"},
    )
    assert resp.status_code == 403


def test_post_inbound_greets_new_patient(sent):
    from app.main import app
    client = TestClient(app)
    raw = json.dumps(_text_webhook("hi")).encode()

    resp = client.post(
        "/webhook/meta", content=raw,
        headers={"X-Hub-Signature-256": _sign(raw), "Content-Type": "application/json"},
    )
    assert resp.status_code == 200
    # First contact → greeting + main menu went out to the patient.
    assert len(sent) == 1
    outbound = sent[0]
    assert outbound["to"] == PATIENT_WA_ID
    # Greeting renders as an interactive menu (options present).
    assert outbound["type"] in ("interactive", "text")


def test_post_bad_signature_rejected(sent):
    from app.main import app
    client = TestClient(app)
    raw = json.dumps(_text_webhook("hi")).encode()

    resp = client.post(
        "/webhook/meta", content=raw,
        headers={"X-Hub-Signature-256": "sha256=deadbeef"},
    )
    assert resp.status_code == 403
    assert sent == []


def test_post_status_receipt_is_noop(sent):
    from app.main import app
    client = TestClient(app)
    payload = {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"value": {
            "metadata": {"display_phone_number": CLINIC_DISPLAY},
            "statuses": [{"id": "wamid.X", "status": "delivered"}],
        }}]}],
    }
    raw = json.dumps(payload).encode()
    resp = client.post("/webhook/meta", content=raw,
                       headers={"X-Hub-Signature-256": _sign(raw)})
    assert resp.status_code == 200
    assert sent == []   # no message → nothing sent
