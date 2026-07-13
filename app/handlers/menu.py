"""The numbered main menu (Session 3).

Numbered plain text, not interactive lists/buttons — the Twilio sandbox has
neither. Track B upgrade (registered sender): swap these for interactive
list messages; only this module and the router should change.

Items 1–5 are stubs until their sessions land (4, 5, 6, 8, 10); item 6 is a
two-step flow that proves the FSM holds state across messages.
"""

MENU_TEXT = (
    "1. Book / reschedule appointment\n"
    "2. Clinic timings & address\n"
    "3. Services offered\n"
    "4. My medicine reminders\n"
    "5. Report status\n"
    "6. Talk to reception\n"
    "\n"
    "Reply with a number. Type 'help' anytime to see this menu again."
)

# Stub replies, distinct per item so routing is observable. Replaced by real
# handlers in: 1 → Session 6, 4 → Session 8, 5 → Session 10.
# (2 and 3 became real in Session 4 — see app/handlers/clinic_info.py.)
STUB_REPLIES = {
    "1": "Appointment booking is coming soon — reception can book you in the meantime.",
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
    "Sorry, I couldn't find that — reply with a number from the menu, "
    "type 'help' to see it again, or type 'reception' to talk to a person."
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


def greeting(clinic_name: str, *, is_new: bool, patient_name: str | None = None) -> str:
    who = f"Hi {patient_name}, w" if patient_name else "W"
    if is_new:
        return (
            f"Namaste! Welcome to {clinic_name}. You're registered for "
            "appointment updates and reminders from the clinic.\n\n"
            "What would you like to do?\n" + MENU_TEXT
        )
    return (
        f"{who}elcome back to {clinic_name}! What would you like to do?\n"
        + MENU_TEXT
    )
