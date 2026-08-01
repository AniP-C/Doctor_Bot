"""The inbound delivery guard: don't answer messages the patient has stopped
waiting on, and don't answer the same message twice.

Both failure modes were observed live on 2026-07-24 — Meta queued webhooks
while the endpoint was unreachable (server restart / stale ngrok URL) and then
replayed the whole backlog in a one-second burst, which the bot answered one by
one. To the patient that looks like the bot messaging them unprompted.
"""
import hashlib
import hmac
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.channels import factory
from app.channels.factory import _meta_channel_for
from app.channels.meta_channel import MetaCloudChannel
from app.config import settings
from app.inbound_guard import SeenMessages, reset_seen, should_process, skip_reason
from app.timeutil import utcnow
from tests.conftest import CLINIC_NUMBER, make_inbound

CLINIC_DISPLAY = "14155238886"
PATIENT_WA = "919812345678"
APP_SECRET = "guard-app-secret"


@pytest.fixture(autouse=True)
def _clean_dedup():
    """Every test starts with an empty dedup window."""
    reset_seen()
    yield
    reset_seen()


# --- SeenMessages -------------------------------------------------------------


def test_seen_reports_new_then_duplicate():
    seen = SeenMessages()
    assert seen.add_if_new("wamid.A") is True
    assert seen.add_if_new("wamid.A") is False
    assert seen.add_if_new("wamid.B") is True


def test_seen_is_bounded_and_evicts_oldest():
    seen = SeenMessages(max_size=3)
    for i in range(5):
        seen.add_if_new(f"wamid.{i}")
    assert len(seen) == 3
    # The oldest two were evicted, so they read as "new" again; recent ones
    # are still remembered (which is what a provider retry actually hits).
    assert seen.add_if_new("wamid.0") is True
    assert seen.add_if_new("wamid.4") is False


def test_empty_message_id_is_never_treated_as_duplicate():
    """An id-less message can't be deduped; dropping them all would be worse
    than a rare repeat."""
    seen = SeenMessages()
    assert seen.add_if_new("") is True
    assert seen.add_if_new("") is True


# --- skip_reason: staleness ---------------------------------------------------


def test_fresh_message_is_processed():
    msg = make_inbound("hi", message_id="wamid.FRESH")
    msg.sent_at = utcnow()
    assert skip_reason(msg) is None


def test_stale_message_is_skipped(monkeypatch):
    """The backlog-replay case: sent long ago, delivered now."""
    monkeypatch.setattr(settings, "inbound_max_age_minutes", 10)
    msg = make_inbound("hi", message_id="wamid.OLD")
    msg.sent_at = utcnow() - timedelta(minutes=45)
    reason = skip_reason(msg)
    assert reason is not None and "stale" in reason


def test_message_just_inside_the_window_is_processed(monkeypatch):
    monkeypatch.setattr(settings, "inbound_max_age_minutes", 10)
    msg = make_inbound("hi", message_id="wamid.EDGE")
    msg.sent_at = utcnow() - timedelta(minutes=9)
    assert skip_reason(msg) is None


def test_message_without_send_time_is_never_stale(monkeypatch):
    """Twilio carries no send time — absence must not mean 'infinitely old'."""
    monkeypatch.setattr(settings, "inbound_max_age_minutes", 10)
    msg = make_inbound("hi", message_id="wamid.NOTIME")
    assert msg.sent_at is None
    assert skip_reason(msg) is None


def test_age_check_disabled_by_zero(monkeypatch):
    monkeypatch.setattr(settings, "inbound_max_age_minutes", 0)
    msg = make_inbound("hi", message_id="wamid.ANCIENT")
    msg.sent_at = utcnow() - timedelta(days=3)
    assert skip_reason(msg) is None


def test_clock_skew_future_message_is_not_stale(monkeypatch):
    """Meta's clock running ahead of ours makes age negative — not stale."""
    monkeypatch.setattr(settings, "inbound_max_age_minutes", 10)
    msg = make_inbound("hi", message_id="wamid.FUTURE")
    msg.sent_at = utcnow() + timedelta(minutes=2)
    assert skip_reason(msg) is None


def test_stale_message_does_not_consume_a_dedup_slot(monkeypatch):
    """A message dropped as stale must not be remembered as 'processed' — if a
    fresh copy ever arrives it should still be answered."""
    monkeypatch.setattr(settings, "inbound_max_age_minutes", 10)
    old = make_inbound("hi", message_id="wamid.SAME")
    old.sent_at = utcnow() - timedelta(hours=2)
    assert skip_reason(old) is not None

    fresh = make_inbound("hi", message_id="wamid.SAME")
    fresh.sent_at = utcnow()
    assert skip_reason(fresh) is None


# --- skip_reason: duplicates --------------------------------------------------


def test_duplicate_delivery_is_skipped():
    first = make_inbound("hi", message_id="wamid.DUP")
    first.sent_at = utcnow()
    second = make_inbound("hi", message_id="wamid.DUP")
    second.sent_at = utcnow()
    assert skip_reason(first) is None
    reason = skip_reason(second)
    assert reason is not None and "duplicate" in reason


def test_should_process_wraps_skip_reason():
    msg = make_inbound("hi", message_id="wamid.W")
    msg.sent_at = utcnow()
    assert should_process(msg) is True
    assert should_process(msg) is False       # same id again


# --- end-to-end over the real webhook ----------------------------------------


@pytest.fixture()
def sent(session_factory, monkeypatch, clinic):
    from app import main
    from app.main import app
    from app.handlers import router

    monkeypatch.setattr(settings, "channel_provider", "meta")
    monkeypatch.setattr(settings, "meta_app_secret", APP_SECRET)
    monkeypatch.setattr(settings, "meta_phone_number_id", "PNID")
    monkeypatch.setattr(settings, "meta_access_token", "tok")
    monkeypatch.setattr(settings, "validate_meta_signature", True)
    monkeypatch.setattr(settings, "inbound_max_age_minutes", 10)
    monkeypatch.setattr(router, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(main, "get_session_factory", lambda: session_factory)

    factory.get_channel.cache_clear()
    _meta_channel_for.cache_clear()
    captured: list[dict] = []
    monkeypatch.setattr(
        MetaCloudChannel, "_post", lambda self, body: captured.append(body) or "wamid.OUT"
    )
    try:
        yield captured
    finally:
        factory.get_channel.cache_clear()
        _meta_channel_for.cache_clear()


def _sign(raw: bytes) -> str:
    return "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()


def _webhook(body: str, *, msg_id: str, age_minutes: int) -> dict:
    ts = int((utcnow() - timedelta(minutes=age_minutes)).timestamp())
    return {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {
            "metadata": {"display_phone_number": CLINIC_DISPLAY, "phone_number_id": "PNID"},
            "contacts": [{"profile": {"name": "Asha"}, "wa_id": PATIENT_WA}],
            "messages": [{"from": PATIENT_WA, "id": msg_id, "type": "text",
                          "timestamp": str(ts), "text": {"body": body}}],
        }}]}],
    }


def _post(client, payload):
    raw = json.dumps(payload).encode()
    return client.post("/webhook/meta", content=raw,
                       headers={"X-Hub-Signature-256": _sign(raw)})


def test_webhook_answers_a_fresh_message(sent):
    from app.main import app
    client = TestClient(app)
    r = _post(client, _webhook("hi", msg_id="wamid.LIVE", age_minutes=0))
    assert r.status_code == 200
    assert len(sent) == 1


def test_webhook_ignores_replayed_backlog(sent):
    """THE regression test: a message sent 40 minutes ago, delivered only now
    because our endpoint was unreachable, must NOT be answered."""
    from app.main import app
    client = TestClient(app)
    r = _post(client, _webhook("hi", msg_id="wamid.BACKLOG", age_minutes=40))
    assert r.status_code == 200      # still 2xx so Meta stops retrying
    assert sent == []                # but no reply went out


def test_webhook_ignores_duplicate_delivery(sent):
    from app.main import app
    client = TestClient(app)
    payload = _webhook("hi", msg_id="wamid.RETRY", age_minutes=0)
    assert _post(client, payload).status_code == 200
    assert _post(client, payload).status_code == 200   # Meta redelivers
    assert len(sent) == 1, "the same message was answered twice"


def test_webhook_burst_of_stale_messages_sends_nothing(sent):
    """The exact 2026-07-24 shape: several DIFFERENT old messages arriving at
    once the moment the server comes back up."""
    from app.main import app
    client = TestClient(app)
    for i in range(5):
        _post(client, _webhook("hi", msg_id=f"wamid.OLD{i}", age_minutes=30 + i))
    assert sent == []


def test_meta_parses_timestamp_into_sent_at():
    """The guard is only as good as the timestamp it reads."""
    ch = MetaCloudChannel(access_token="t", phone_number_id="P")
    ts = int(utcnow().timestamp())
    msgs = ch.messages_from_webhook(_webhook("hi", msg_id="wamid.TS", age_minutes=0))
    assert len(msgs) == 1
    assert msgs[0].sent_at is not None
    assert abs(msgs[0].sent_at.timestamp() - ts) < 5


def test_meta_tolerates_missing_or_bad_timestamp():
    ch = MetaCloudChannel(access_token="t", phone_number_id="P")
    payload = _webhook("hi", msg_id="wamid.BAD", age_minutes=0)
    payload["entry"][0]["changes"][0]["value"]["messages"][0]["timestamp"] = "not-a-number"
    assert ch.messages_from_webhook(payload)[0].sent_at is None

    del payload["entry"][0]["changes"][0]["value"]["messages"][0]["timestamp"]
    assert ch.messages_from_webhook(payload)[0].sent_at is None
