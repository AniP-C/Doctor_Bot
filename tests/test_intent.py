"""Session 5 acceptance tests: covered keywords route correctly from free
text (not just menu digits); unmatched text logs to a queryable place and
gets the fallback reply; the IntentClassifier seam exists with
RuleBasedClassifier as the only wired implementation.
"""
import pytest

from app.conversation import InMemoryConversationStore
from app.handlers import clinic_info, menu
from app.handlers.router import handle_message
from app.intent import Intent, RuleBasedClassifier, get_intent_classifier
from app.repositories import clinic_profiles, unmatched_messages
from tests.conftest import FakeChannel, make_inbound

# --- the classifier itself ----------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        # timings / address / location
        ("what are your timings?", Intent.TIMINGS),
        ("Timing", Intent.TIMINGS),
        ("when do you open", Intent.TIMINGS),
        ("are you closed on sunday", Intent.TIMINGS),
        ("address pls", Intent.TIMINGS),
        ("where is the clinic located?", Intent.TIMINGS),
        ("clinic kitne baje khulta hai", Intent.TIMINGS),
        # services
        ("what services do you offer", Intent.SERVICES),
        ("do you have any treatments for kids", Intent.SERVICES),
        # reception / human
        ("reception", Intent.RECEPTION),
        ("I want to talk to a person", Intent.RECEPTION),
        ("can I speak to the doctor", Intent.RECEPTION),
        ("human please", Intent.RECEPTION),
        # booking (Session 9) — beats TIMINGS for "book a time" phrasing
        ("i want to book an appointment", Intent.BOOKING),
        ("appointment mil sakta hai?", Intent.BOOKING),
        ("can I reschedule my visit", Intent.BOOKING),
        ("doctor se milna hai", Intent.BOOKING),
        ("book a time for tomorrow", Intent.BOOKING),
        # thanks / bye
        ("thanks a lot!", Intent.THANKS),
        ("thank you", Intent.THANKS),
        ("ok bye", Intent.THANKS),
        ("dhanyavad", Intent.THANKS),
        # greetings — whole-message only
        ("hi", Intent.GREETING),
        ("Namaste!", Intent.GREETING),
        ("good morning", Intent.GREETING),
        ("hiii", Intent.GREETING),
        # priority: a greeting leading into a question takes the question
        ("hi, what are your timings?", Intent.TIMINGS),
        ("thanks, where are you located?", Intent.TIMINGS),
        # unmatched
        ("my eye hurts since yesterday", None),
        ("", None),
        ("   ", None),
    ],
)
def test_rule_based_classification(text, expected):
    assert RuleBasedClassifier().classify(text) == expected


def test_factory_is_rules_only_without_gemini_key():
    classifier = get_intent_classifier()
    assert isinstance(classifier, RuleBasedClassifier)


# --- through the router --------------------------------------------------------


@pytest.fixture()
def seeded(session_factory, clinic):
    with session_factory() as session:
        clinic_profiles.upsert_profile(
            session,
            clinic_id=clinic.id,
            address="12 MG Road, Indore",
            timings={"mon": [["09:00", "13:00"]]},
            services=[{"name": "Eye checkup"}],
        )
        session.commit()
    return clinic


@pytest.fixture()
def convo(session_factory, seeded):
    channel = FakeChannel()
    store = InMemoryConversationStore()

    def send(text, message_id="SM1"):
        handle_message(
            channel,
            make_inbound(text, message_id=message_id),
            session_factory=session_factory,
            store=store,
        )
        return channel.sent[-1].as_plain_text()

    send("Hi")  # greet → main_menu; free text below is classified, not menu digits
    return send


def test_free_text_timings_routes_to_clinic_info(convo):
    reply = convo("what are your timings?")
    assert "Mon: 9:00 am–1:00 pm" in reply
    assert "Address: 12 MG Road, Indore" in reply


def test_free_text_services_routes_to_clinic_info(convo):
    assert "• Eye checkup" in convo("which services do you offer?")


def test_free_text_reception_enters_two_step_flow(convo):
    assert convo("I want to talk to a person") == menu.RECEPTION_PROMPT
    assert convo("please call me back", "SM77") == menu.RECEPTION_ACK


def test_greeting_and_thanks_replies(convo):
    assert "1. Book appointment" in convo("hello")
    assert convo("thank you!") == menu.THANKS_REPLY


def test_unmatched_text_logged_and_falls_back(session_factory, seeded, convo):
    reply = convo("my eye hurts since yesterday", message_id="SM42")
    assert menu.FALLBACK_TEXT in reply

    with session_factory() as session:
        [entry] = unmatched_messages.list_unmatched(session, clinic_id=seeded.id)
        assert entry.text == "my eye hurts since yesterday"
        assert entry.message_id == "SM42"
        assert entry.patient_id is not None

    # Matched free text must NOT pollute the review queue.
    convo("timings?")
    with session_factory() as session:
        assert len(unmatched_messages.list_unmatched(session, clinic_id=seeded.id)) == 1


def test_digits_still_win_over_intent_keywords(convo):
    # "2" is a menu choice, never classified as free text.
    assert "Address: 12 MG Road, Indore" in convo("2")
