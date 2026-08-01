"""Dashboard clinic knowledge-base editor: the /internal/clinic-profile
GET + PUT that back the "Clinic info" tab (address, timings, services,
Google review link) — every field optional."""
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.internal_api import get_db_factory, get_messaging_channel
from app.repositories import clinic_profiles, clinics
from tests.conftest import CLINIC_NUMBER, FakeChannel

AUTH = {"Authorization": "Bearer test-token"}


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


def _get(client):
    return client.get(
        "/internal/clinic-profile",
        params={"clinic_whatsapp_number": CLINIC_NUMBER}, headers=AUTH,
    ).json()


def test_get_empty_profile(client, clinic):
    assert _get(client) == {
        "address": None, "maps_url": None, "timings": None, "services": None,
        "google_review_url": None,
    }


def test_save_and_read_full_profile(client, clinic, session_factory):
    body = {
        "clinic_whatsapp_number": CLINIC_NUMBER,
        "address": "12 MG Road, Indore 452001",
        "google_review_url": "https://g.page/r/xyz/review",
        "timings": {"mon": [["09:00", "13:00"], ["17:00", "20:00"]], "sun": []},
        "services": [
            {"name": "Eye checkup", "description": "comprehensive vision test"},
            {"name": "Cataract surgery"},
        ],
    }
    r = client.put("/internal/clinic-profile", json=body, headers=AUTH)
    assert r.status_code == 200, r.text

    got = _get(client)
    assert got["address"] == "12 MG Road, Indore 452001"
    assert got["google_review_url"] == "https://g.page/r/xyz/review"
    # empty "sun" dropped — closed is represented by absence
    assert got["timings"] == {"mon": [["09:00", "13:00"], ["17:00", "20:00"]]}
    assert got["services"] == [
        {"name": "Eye checkup", "description": "comprehensive vision test"},
        {"name": "Cataract surgery"},
    ]

    # And the patient-facing formatter reads exactly what was saved.
    from app.handlers.clinic_info import format_timings_reply, format_services_reply
    with session_factory() as session:
        profile = clinic_profiles.get_profile(session, clinic_id=clinic.id)
        assert "9:00 am–1:00 pm" in format_timings_reply(clinic.name, profile)
        assert "Eye checkup" in format_services_reply(clinic.name, profile)


def test_clearing_a_field(client, clinic):
    client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": CLINIC_NUMBER, "address": "Somewhere",
    }, headers=AUTH)
    assert _get(client)["address"] == "Somewhere"

    # Full-form save with address omitted clears it (form-clear semantics).
    client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": CLINIC_NUMBER, "services": [{"name": "X"}],
    }, headers=AUTH)
    got = _get(client)
    assert got["address"] is None
    assert got["services"] == [{"name": "X"}]


def test_blank_strings_become_null(client, clinic):
    client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": CLINIC_NUMBER, "address": "   ", "google_review_url": "",
    }, headers=AUTH)
    got = _get(client)
    assert got["address"] is None and got["google_review_url"] is None


def test_blank_service_rows_are_skipped(client, clinic):
    client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": CLINIC_NUMBER,
        "services": [{"name": "Real"}, {"name": "  "}, {"name": ""}],
    }, headers=AUTH)
    assert _get(client)["services"] == [{"name": "Real"}]


def test_invalid_timings_rejected(client, clinic):
    bad = client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": CLINIC_NUMBER,
        "timings": {"mon": [["9am", "1pm"]]},
    }, headers=AUTH)
    assert bad.status_code == 422

    reversed_range = client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": CLINIC_NUMBER,
        "timings": {"mon": [["20:00", "09:00"]]},
    }, headers=AUTH)
    assert reversed_range.status_code == 422

    unknown_day = client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": CLINIC_NUMBER,
        "timings": {"funday": [["09:00", "10:00"]]},
    }, headers=AUTH)
    assert unknown_day.status_code == 422


def test_clinic_token_scoped_to_own_clinic(client, session_factory, clinic):
    with session_factory() as session:
        c = clinics.get_clinic_by_whatsapp_number(session, CLINIC_NUMBER)
        clinics.set_dashboard_token(session, c, "clinicA")
        clinics.create_clinic(session, name="Other", whatsapp_number="+15550000000")
        session.commit()
    hdr = {"Authorization": "Bearer clinicA"}

    assert client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": CLINIC_NUMBER, "address": "Mine",
    }, headers=hdr).status_code == 200

    assert client.put("/internal/clinic-profile", json={
        "clinic_whatsapp_number": "+15550000000", "address": "Not mine",
    }, headers=hdr).status_code == 403
