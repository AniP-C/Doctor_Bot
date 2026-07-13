"""Session 4 acceptance tests: menu items 2 & 3 answer from the seeded
clinic profile — correctly formatted, sourced from the DB (proven by editing
the profile and seeing the reply change), never hardcoded in the handler.
"""
import pytest

from app.conversation import InMemoryConversationStore
from app.handlers import clinic_info
from app.handlers.router import handle_message
from app.models import ClinicProfile
from app.repositories import clinic_profiles
from scripts.set_clinic_profile import parse_profile_data
from tests.conftest import FakeChannel, make_inbound

TIMINGS = {
    "mon": [["09:00", "13:00"], ["17:00", "20:00"]],
    "tue": [["09:00", "13:00"], ["17:00", "20:00"]],
    "wed": [["09:00", "13:00"], ["17:00", "20:00"]],
    "thu": [["09:00", "13:00"], ["17:00", "20:00"]],
    "fri": [["09:00", "13:00"], ["17:00", "20:00"]],
    "sat": [["09:00", "14:00"]],
    # sun omitted on purpose — must display as Closed
}
SERVICES = [
    {"name": "Eye checkup", "description": "vision test and screening"},
    {"name": "Vaccinations"},
]
ADDRESS = "12 MG Road, Indore 452001"


@pytest.fixture()
def seeded_profile(session_factory, clinic):
    with session_factory() as session:
        clinic_profiles.upsert_profile(
            session,
            clinic_id=clinic.id,
            address=ADDRESS,
            timings=TIMINGS,
            services=SERVICES,
        )
        session.commit()
    return clinic


# --- formatting -------------------------------------------------------------


def test_timings_grouped_split_shifts_and_closed_day():
    profile = ClinicProfile(address=ADDRESS, timings=TIMINGS)
    reply = clinic_info.format_timings_reply("Demo Clinic", profile)
    assert "Mon–Fri: 9:00 am–1:00 pm, 5:00 pm–8:00 pm" in reply
    assert "Sat: 9:00 am–2:00 pm" in reply
    assert "Sun: Closed" in reply
    assert f"Address: {ADDRESS}" in reply


def test_time_rendering_noon_and_midnight():
    profile = ClinicProfile(timings={"sun": [["00:15", "12:00"]]})
    reply = clinic_info.format_timings_reply("Demo Clinic", profile)
    assert "Sun: 12:15 am–12:00 pm" in reply


def test_services_bulleted_with_optional_description():
    profile = ClinicProfile(services=SERVICES)
    reply = clinic_info.format_services_reply("Demo Clinic", profile)
    assert "• Eye checkup — vision test and screening" in reply
    assert "• Vaccinations" in reply
    assert "Reply 1 to book" in reply


def test_missing_profile_falls_back_gracefully():
    assert clinic_info.format_timings_reply("X", None) == clinic_info.TIMINGS_NOT_SET
    assert clinic_info.format_services_reply("X", None) == clinic_info.SERVICES_NOT_SET
    empty = ClinicProfile()
    assert clinic_info.format_timings_reply("X", empty) == clinic_info.TIMINGS_NOT_SET
    assert clinic_info.format_services_reply("X", empty) == clinic_info.SERVICES_NOT_SET


# --- repository / admin edit path -------------------------------------------


def test_upsert_is_partial_and_editable(session_factory, seeded_profile):
    clinic = seeded_profile
    with session_factory() as session:
        clinic_profiles.upsert_profile(
            session, clinic_id=clinic.id, address="New address, Bhopal"
        )
        session.commit()
    with session_factory() as session:
        profile = clinic_profiles.get_profile(session, clinic_id=clinic.id)
        assert profile.address == "New address, Bhopal"   # changed
        assert profile.timings == TIMINGS                 # untouched
        assert profile.services == SERVICES               # untouched


# --- CLI validation ----------------------------------------------------------


def test_parse_profile_data_accepts_valid_input():
    data = parse_profile_data(
        {"address": " 12 MG Road ", "timings": TIMINGS, "services": SERVICES}
    )
    assert data["address"] == "12 MG Road"
    assert data["timings"] == TIMINGS and data["services"] == SERVICES


@pytest.mark.parametrize(
    "raw, fragment",
    [
        ({"timings": {"monday": []}}, "unknown day"),
        ({"timings": {"mon": [["9:00", "13:00"]]}}, "24h"),          # not HH:MM
        ({"timings": {"mon": [["14:00", "13:00"]]}}, "before close"),
        ({"services": []}, "non-empty list"),
        ({"services": [{"description": "no name"}]}, "name"),
        ({"address": "   "}, "non-empty string"),
        ({"colour": "blue"}, "unknown keys"),
        ({}, "none of"),
    ],
)
def test_parse_profile_data_rejects_bad_input(raw, fragment):
    with pytest.raises(ValueError, match=fragment):
        parse_profile_data(raw)


# --- end-to-end through the router (the "done when") -------------------------


def test_menu_items_2_and_3_serve_seeded_data_from_db(session_factory, seeded_profile):
    channel = FakeChannel()
    store = InMemoryConversationStore()

    def send(text, message_id="SM1"):
        handle_message(
            channel,
            make_inbound(text, message_id=message_id),
            session_factory=session_factory,
            store=store,
        )
        return channel.sent[-1].text

    send("Hi")  # greet → main_menu
    timings_reply = send("2")
    assert "Mon–Fri: 9:00 am–1:00 pm, 5:00 pm–8:00 pm" in timings_reply
    assert f"Address: {ADDRESS}" in timings_reply

    services_reply = send("3")
    assert "• Eye checkup — vision test and screening" in services_reply

    # Sourced from the DB, not hardcoded: edit the profile, ask again.
    with session_factory() as session:
        clinic_profiles.upsert_profile(
            session,
            clinic_id=seeded_profile.id,
            address="Relocated: 99 New Palasia, Indore",
            services=[{"name": "Physiotherapy"}],
        )
        session.commit()

    assert "Relocated: 99 New Palasia, Indore" in send("2")
    updated_services = send("3")
    assert "• Physiotherapy" in updated_services
    assert "Eye checkup" not in updated_services
