"""Rule-based intent matcher — v1, 100% deterministic on purpose.

Covers the highest-frequency free-text queries only. Patterns are checked
in PRIORITY ORDER: the most action-specific intent wins, so
"hi, what are your timings?" is TIMINGS (not GREETING) and "thanks, where
are you located?" is TIMINGS (not THANKS). GREETING only matches when the
whole message is a greeting.

Known v1 limits (fine — unmatched text is logged and reviewed, feeding the
v2 LLM classifier): English + a few ubiquitous romanized-Hindi words only
(full EN/HI/Hinglish handling is Session 13); "where is my report?" will
hit TIMINGS via "where" — report-status keywords arrive with Session 10.
"""
import re

from app.intent.base import Intent, IntentClassifier

_PRIORITIZED_PATTERNS: list[tuple[Intent, re.Pattern[str]]] = [
    (
        Intent.RECEPTION,
        re.compile(
            r"\breception(ist)?\b"
            r"|\b(talk|speak) to (a |an |the )?(person|someone|human|doctor|staff)\b"
            r"|\bhuman\b|\bagent\b",
            re.IGNORECASE,
        ),
    ),
    (
        # Wants an appointment. Checked before TIMINGS so "book a time" and
        # "appointment kab milega" go to booking, not the timings answer.
        Intent.BOOKING,
        re.compile(
            r"\bappointments?\b|\bbook(ing)?\b|\breschedule\b"
            r"|\bslots?\b|\bvisit\b|\bmilna (hai|tha)\b|\bdikhana\b",
            re.IGNORECASE,
        ),
    ),
    (
        Intent.TIMINGS,
        re.compile(
            r"\btimings?\b|\btime\b|\bhours\b|\bopen(ing|s)?\b|\bclos(e|es|ed|ing)\b"
            r"|\baddress\b|\blocation\b|\blocated\b|\bwhere\b|\bdirections?\b"
            r"|\bkitne baje\b|\bkab (khulta|khulti|band)\b",
            re.IGNORECASE,
        ),
    ),
    (
        Intent.SERVICES,
        re.compile(
            r"\bservices?\b|\btreatments?\b|\bfacilit(y|ies)\b|\boffer(s|ed|ing)?\b",
            re.IGNORECASE,
        ),
    ),
    (
        Intent.THANKS,
        re.compile(
            r"\bthanks?\b|\bthank (you|u)\b|\bthx\b|\bdhanyavad\b|\bshukriya\b"
            r"|\bbye\b|\bgood ?bye\b",
            re.IGNORECASE,
        ),
    ),
    (
        # Whole-message match only: a greeting that *leads into* a question
        # must fall through to the question's intent above.
        Intent.GREETING,
        re.compile(
            r"^\s*(hi+|hey+|hello+|namaste|namaskar|good (morning|afternoon|evening))"
            r"[\s!.,]*$",
            re.IGNORECASE,
        ),
    ),
]


class RuleBasedClassifier(IntentClassifier):
    def classify(self, text: str) -> Intent | None:
        if not text or not text.strip():
            return None
        for intent, pattern in _PRIORITIZED_PATTERNS:
            if pattern.search(text):
                return intent
        return None
