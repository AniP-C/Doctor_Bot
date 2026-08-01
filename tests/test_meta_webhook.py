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
    from app import main
    from app.main import app
    from app.handlers import router

    monkeypatch.setattr(settings, "channel_provider", "meta")
    monkeypatch.setattr(settings, "meta_app_secret", APP_SECRET)
    monkeypatch.setattr(settings, "meta_verify_token", VERIFY_TOKEN)
    monkeypatch.setattr(settings, "meta_phone_number_id", "PNID123")
    monkeypatch.setattr(settings, "meta_access_token", "tok")
    monkeypatch.setattr(settings, "validate_meta_signature", True)
    # The webhook resolves the tenant (routing AND per-clinic signature/verify
    # lookups) via these session factories — point both at the test DB.
    monkeypatch.setattr(router, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(main, "get_session_factory", lambda: session_factory)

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


# --- per-clinic Meta app (own app secret + verify token) --------------------

CLINIC2_NUMBER = "+15551443195"
CLINIC2_DISPLAY = "15551443195"
CLINIC2_SECRET = "riddhi-app-secret"
CLINIC2_VERIFY = "riddhi-verify-token"


def _sign_with(raw: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def _text_webhook_for(display: str, body: str) -> dict:
    payload = _text_webhook(body)
    payload["entry"][0]["changes"][0]["value"]["metadata"]["display_phone_number"] = display
    return payload


def _make_own_app_clinic(session_factory):
    from app.repositories import clinics
    with session_factory() as s:
        c = clinics.create_clinic(s, name="Riddhi", whatsapp_number=CLINIC2_NUMBER)
        clinics.set_whatsapp_config(
            s, c, meta_phone_number_id="PNID_R", meta_access_token="tokR",
            meta_app_secret=CLINIC2_SECRET, meta_verify_token=CLINIC2_VERIFY,
        )
        s.commit()


def test_inbound_verified_with_the_clinics_own_app_secret(sent, session_factory):
    _make_own_app_clinic(session_factory)
    from app.main import app
    client = TestClient(app)
    raw = json.dumps(_text_webhook_for(CLINIC2_DISPLAY, "hi")).encode()
    # Signed with the CLINIC's own app secret (not the global one) → accepted.
    resp = client.post(
        "/webhook/meta", content=raw,
        headers={"X-Hub-Signature-256": _sign_with(raw, CLINIC2_SECRET)},
    )
    assert resp.status_code == 200
    assert len(sent) == 1                       # the clinic replied
    assert sent[0]["to"] == PATIENT_WA_ID


def test_inbound_to_own_app_clinic_rejects_global_secret(sent, session_factory):
    _make_own_app_clinic(session_factory)
    from app.main import app
    client = TestClient(app)
    raw = json.dumps(_text_webhook_for(CLINIC2_DISPLAY, "hi")).encode()
    # A number on its OWN app must be signed by its OWN secret — the global
    # secret must NOT be accepted for it.
    resp = client.post(
        "/webhook/meta", content=raw,
        headers={"X-Hub-Signature-256": _sign(raw)},   # global APP_SECRET
    )
    assert resp.status_code == 403
    assert sent == []


def test_shared_app_clinic_still_verifies_with_global_secret(sent):
    # The default `clinic` (CLINIC_NUMBER) has no own app secret → global used.
    from app.main import app
    client = TestClient(app)
    raw = json.dumps(_text_webhook("hi")).encode()
    resp = client.post(
        "/webhook/meta", content=raw,
        headers={"X-Hub-Signature-256": _sign(raw)},
    )
    assert resp.status_code == 200
    assert len(sent) == 1


def test_get_verification_accepts_per_clinic_verify_token(sent, session_factory):
    _make_own_app_clinic(session_factory)
    from app.main import app
    client = TestClient(app)
    resp = client.get(
        "/webhook/meta",
        params={"hub.mode": "subscribe", "hub.verify_token": CLINIC2_VERIFY,
                "hub.challenge": "99"},
    )
    assert resp.status_code == 200
    assert resp.text == "99"
