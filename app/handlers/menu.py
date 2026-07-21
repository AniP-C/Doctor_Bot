"""The main menu (Session 3; tappable since Session 9).

The menu is a list of Options with digit ids. On WhatsApp it renders as a
native list message (tap to choose); wherever that isn't possible the
adapter falls back to the same old numbered text. Typing the number always
works — taps and typed digits hit the exact same routing (`match_choice`).

Items 4 and 5 are stubs until their sessions land (8's chat side, 10).
"""
from app.channels.base import Option
from app.handlers.reply import Reply

MENU_OPTIONS = [
    Option("1", "Book appointment", "New, reschedule or cancel"),
    Option("2", "Timings & address", "Opening hours & directions"),
    Option("3", "Services", "What the clinic offers"),
    Option("4", "Medicine reminders", "Your medicine schedule"),
    Option("5", "Report status", "Is my report ready?"),
    Option("6", "Talk to reception", "Message the front desk"),
]

MENU_PROMPT = "What would you like to do?"

# Stub replies, distinct per item so routing is observable. Replaced by real
# handlers in: 4 → Session 8 (chat side pending), 5 → Session 10.
# (2/3 became real in Session 4, 1 in Session 6.)
STUB_REPLIES = {
    "4": "Medicine reminders are coming soon.",
    "5": "Report status checks are coming soon.",
}

RECEPTION_PROMPT = (
    "Sure — type your message for reception and we'll pass it on."
)
RECEPTION_ACK = (
    "Thanks! Reception has been notified and will reply to you here."
)

FALLBACK_TEXT = (
    "Sorry, I couldn't find that — pick an option below, or type "
    "'reception' to talk to a person."
)

THANKS_REPLY = (
    "You're welcome — take care! Type 'help' anytime to see the menu."
)

# Tolerate spelled-out digits and trivial decoration ("1.", " one ").
_WORDS_TO_DIGITS = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
}


def match_choice(text: str) -> str | None:
    """Normalize a reply to a menu digit '1'–'6', or None if it isn't one."""
    normalized = (text or "").strip().lower().rstrip(".)")
    normalized = _WORDS_TO_DIGITS.get(normalized, normalized)
    return normalized if normalized in {"1", "2", "3", "4", "5", "6"} else None


def is_help(text: str) -> bool:
    return (text or "").strip().lower() in {"help", "menu"}


def menu_reply(lead_in: str = MENU_PROMPT) -> Reply:
    """`lead_in` + the tappable menu."""
    return Reply(lead_in, list(MENU_OPTIONS))


def fallback_reply() -> Reply:
    return Reply(FALLBACK_TEXT, list(MENU_OPTIONS))


def greeting(clinic_name: str, *, is_new: bool, patient_name: str | None = None) -> Reply:
    if is_new:
        lead_in = (
            f"Namaste! Welcome to {clinic_name}. You're registered for "
            "appointment updates and reminders from the clinic.\n\n"
            + MENU_PROMPT
        )
        return menu_reply(lead_in)
    who = f"Hi {patient_name}, w" if patient_name else "W"
    return menu_reply(f"{who}elcome back to {clinic_name}! {MENU_PROMPT}")
