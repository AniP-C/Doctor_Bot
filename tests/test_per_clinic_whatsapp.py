"""Per-clinic WhatsApp (multi-tenant sending) + clinic location (maps link).

A clinic with its own Meta credentials sends from its OWN number; a clinic
without any falls back to the shared/default channel exactly as before. The
access token is a secret and is never returned by the API. Location (address +
Google Maps link) is captured at onboarding and shown in the directions reply.
"""
import pytest
from fastapi.testclient import TestClient

from app.channels.factory import _meta_channel_for, get_channel_for_clinic
from app.channels.meta_channel import MetaCloudChannel
from app.config import settings
from app.handlers import clinic_info
from app.internal_api import get_db_factory, get_messaging_channel
from app.models import ClinicProfile
from app.repositories import clinics
from tests.conftest import CLINIC_NUMBER, FakeChannel

ADMIN = {"Authorization": "Bearer test-token"}


@pytest.fixture()
def channel():
    return FakeChannel()


@pytest.fixture()
def client(session_factory, channel, monkeypatch):
    from app.main import app

    monkeypatch.setattr(settings, "internal_api_token", "test-token")
    app.dependency_overrides[get_db_factory] = lambda: session_factory
    app.dependency_overrides[get_messaging_channel] = lambda: channel
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _set_token(session_factory, whatsapp_number, token):
    with session_factory() as session:
        c = clinics.get_clinic_by_whatsapp_number(session, whatsapp_number)
        clinics.set_dashboard_token(session, c, token)
        session.commit()


class _ClinicStub:
    """Minimal stand-in with just the attributes the factory reads."""
    def __init__(self, pnid=None, tok=None):
        self.meta_phone_number_id = pnid
        self.meta_access_token = tok


# --- channel resolution ------------------------------------------------------


def test_channel_falls_back_when_clinic_has_no_config():
    fake = FakeChannel()
    # No per-clinic creds → the supplied fallback is used verbatim (unchanged
    # behavior for every existing single-number setup).
    assert get_channel_for_clinic(_ClinicStub(), fallback=fake) is fake


def test_channel_uses_clinic_number_falling_back_to_global_token(monkeypatch):
    _meta_channel_for.cache_clear()
    monkeypatch.setattr(settings, "channel_provider", "meta")
    monkeypatch.setattr(settings, "meta_access_token", "GLOBAL_TOKEN")
    ch = get_channel_for_clinic(_ClinicStub(pnid="PNID_OWN"), fallback=FakeChannel())
    assert isinstance(ch, MetaCloudChannel)
    assert ch._phone_number_id == "PNID_OWN"     # its own number
    assert ch._token == "GLOBAL_TOKEN"           # token falls back to global


def test_channel_uses_clinic_token_when_set(monkeypatch):
    _meta_channel_for.cache_clear()
    monkeypatch.setattr(settings, "channel_provider", "meta")
    ch = get_channel_for_clinic(_ClinicStub(pnid="PNID_C", tok="TOKEN_C"), fallback=FakeChannel())
    assert ch._phone_number_id == "PNID_C" and ch._token == "TOKEN_C"


# --- onboarding with own WhatsApp + location --------------------------------


def test_onboard_with_own_whatsapp_and_location_never_leaks_token(client):
    r = client.post(
        "/internal/clinics",
        json={
            "name": "OwnNum Clinic", "whatsapp_number": "+15559990001",
            "meta_phone_number_id": "PNID_X", "meta_access_token": "super-secret-token",
            "address": "Plot 27, behind City School, Indore",
            "maps_url": "https://maps.app.goo.gl/abc123",
        },
        headers=ADMIN,
    )
    assert r.status_code == 200, r.text
    c = r.json()["clinic"]
    assert c["has_whatsapp_config"] is True
    assert c["meta_phone_number_id"] == "PNID_X"
    assert "meta_access_token" not in c
    # The secret token must not appear anywhere in the response body.
    assert "super-secret-token" not in r.text

    # Location landed on the profile and comes back via the profile GET.
    prof = client.get(
        "/internal/clinic-profile",
        params={"clinic_whatsapp_number": "+15559990001"}, headers=ADMIN,
    ).json()
    assert prof["address"] == "Plot 27, behind City School, Indore"
    assert prof["maps_url"] == "https://maps.app.goo.gl/abc123"


def test_onboard_without_config_is_shared(client):
    r = client.post(
        "/internal/clinics",
        json={"name": "Shared Clinic", "whatsapp_number": "+15559990002"},
        headers=ADMIN,
    )
    assert r.json()["clinic"]["has_whatsapp_config"] is False
    assert r.json()["clinic"]["meta_phone_number_id"] is None


# --- whatsapp-config endpoint (admin-only, token write-only) -----------------


def test_whatsapp_config_is_admin_only(client, session_factory, clinic):
    _set_token(session_factory, CLINIC_NUMBER, "clinicA")
    cid = client.get("/internal/clinics", headers=ADMIN).json()[0]["id"]
    r = client.put(
        f"/internal/clinics/{cid}/whatsapp-config",
        json={"meta_phone_number_id": "P"},
        headers={"Authorization": "Bearer clinicA"},
    )
    assert r.status_code == 403


def test_app_secret_and_verify_token_never_leak(client, session_factory, clinic):
    cid = client.get("/internal/clinics", headers=ADMIN).json()[0]["id"]
    r = client.put(
        f"/internal/clinics/{cid}/whatsapp-config",
        json={"meta_phone_number_id": "PNID_R", "meta_access_token": "tokR",
              "meta_app_secret": "app-secret-nono", "meta_verify_token": "verify-nono"},
        headers=ADMIN,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_app_secret"] is True
    assert body["has_verify_token"] is True
    # Neither secret appears anywhere in the response.
    assert "app-secret-nono" not in r.text
    assert "verify-nono" not in r.text
    # Nor in the clinic list.
    assert "app-secret-nono" not in client.get("/internal/clinics", headers=ADMIN).text
    # But they were actually persisted.
    with session_factory() as session:
        c = clinics.get_clinic_by_whatsapp_number(session, CLINIC_NUMBER)
        assert c.meta_app_secret == "app-secret-nono"
        assert c.meta_verify_token == "verify-nono"


def test_onboard_with_own_meta_app(client):
    r = client.post(
        "/internal/clinics",
        json={"name": "Own App Clinic", "whatsapp_number": "+15559990003",
              "meta_phone_number_id": "PNID_OWN", "meta_access_token": "tokk",
              "meta_app_secret": "onboard-secret", "meta_verify_token": "onboard-verify"},
        headers=ADMIN,
    )
    assert r.status_code == 200, r.text
    c = r.json()["clinic"]
    assert c["has_app_secret"] is True and c["has_verify_token"] is True
    assert "onboard-secret" not in r.text


def test_whatsapp_config_set_then_token_kept_on_id_only_update(
    client, session_factory, clinic
):
    cid = client.get("/internal/clinics", headers=ADMIN).json()[0]["id"]

    r = client.put(
        f"/internal/clinics/{cid}/whatsapp-config",
        json={"meta_phone_number_id": "PNID9", "meta_access_token": "tok9"},
        headers=ADMIN,
    )
    assert r.status_code == 200, r.text
    assert r.json()["has_whatsapp_config"] is True
    assert r.json()["meta_phone_number_id"] == "PNID9"
    assert "tok9" not in r.text                      # token never echoed

    # Update ONLY the phone number id (omit token) → token must be retained.
    r2 = client.put(
        f"/internal/clinics/{cid}/whatsapp-config",
        json={"meta_phone_number_id": "PNID10"},
        headers=ADMIN,
    )
    assert r2.json()["meta_phone_number_id"] == "PNID10"
    with session_factory() as session:
        c = clinics.get_clinic_by_whatsapp_number(session, CLINIC_NUMBER)
        assert c.meta_access_token == "tok9"         # kept, not wiped

    # Clearing the phone number id ("") reverts to the shared number.
    r3 = client.put(
        f"/internal/clinics/{cid}/whatsapp-config",
        json={"meta_phone_number_id": ""},
        headers=ADMIN,
    )
    assert r3.json()["meta_phone_number_id"] is None


# --- location surfaces in the directions reply -------------------------------


def test_directions_reply_includes_maps_link():
    profile = ClinicProfile(
        address="Plot 27, behind City School",
        maps_url="https://maps.app.goo.gl/xyz",
    )
    reply = clinic_info.format_timings_reply("DivyaDrishti", profile)
    assert "Plot 27, behind City School" in reply
    assert "https://maps.app.goo.gl/xyz" in reply
    assert "Directions" in reply


def test_directions_reply_maps_only_still_shows():
    profile = ClinicProfile(maps_url="https://maps.app.goo.gl/only")
    reply = clinic_info.format_timings_reply("X", profile)
    assert "https://maps.app.goo.gl/only" in reply
    # An empty profile (no timings/address/maps) still falls back gracefully.
    assert clinic_info.format_timings_reply("X", ClinicProfile()) == clinic_info.TIMINGS_NOT_SET
