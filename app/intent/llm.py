"""Gemini-backed intent classification (Session 9) — the "v2 LLM classifier"
the Session-5 seam was built for.

Where AI is allowed in this product, and where it is not:
- ALLOWED (here): mapping a free-text patient message to ONE fixed Intent
  label. The LLM picks from a closed list — it never writes patient-facing
  text. Whatever the label, the reply the patient sees is the same
  operator-entered content the menu buttons serve.
- NOT ALLOWED (unchanged guardrails): generating clinic facts (timings,
  address, services are served verbatim from clinic_profiles), diagnosing,
  or free-form chatting about health.

Flow: rules first (free, instant, deterministic); this classifier only runs
when the rules miss AND GEMINI_API_KEY is configured. Any API error or
timeout degrades to "unmatched" — the patient gets the normal fallback menu
and the text still lands in the unmatched_messages review queue. The bot
never breaks because Gemini is down.

Why Gemini (an ADR of sorts): the task is a single-label classification
over short EN/Hindi/Hinglish messages — any frontier-family small model
handles it; the deciding factors are cost and what's already paid for.
Flash-class models are fast (<1s), effectively free at this volume
(~thousands of messages/month), and strong on Indian-language text.
"""
import json
import logging
import time

import httpx

from app.intent.base import Intent, IntentClassifier

logger = logging.getLogger(__name__)

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"

# The closed label set. "unknown" is the model's escape hatch — it maps to
# None, i.e. the normal unmatched flow.
_LABELS = [intent.value for intent in Intent] + ["unknown"]

_SYSTEM_PROMPT = """You classify ONE WhatsApp message sent by a patient to an Indian \
clinic's assistant. Messages may be in English, Hindi (Devanagari script), \
or romanized Hindi/Hinglish.

Pick exactly one label:
- timings: asking about opening hours/days, timings, address, location, directions
- services: asking what treatments, services, or facilities the clinic offers
- booking: wants to book, reschedule, or cancel an appointment / meet the doctor
- reception: wants to talk to a human, reception, or staff
- greeting: the message is ONLY a greeting (hi/hello/namaste), nothing else
- thanks: the message is ONLY thanks or goodbye
- unknown: anything else — symptoms, medical questions, reports, prices, unclear text

If in doubt, answer unknown. Never guess a specific label for a medical or \
unclear message."""


class GeminiIntentClassifier(IntentClassifier):
    """One HTTPS call per classify; structured (enum) output; hard timeout."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-2.5-flash",
        *,
        timeout_seconds: float = 4.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds
        self._transport = transport  # tests inject httpx.MockTransport

    def classify(self, text: str) -> Intent | None:
        if not text or not text.strip():
            return None
        try:
            label = self._generate_label(text.strip()[:500])
        except Exception as exc:
            # Degrade, never break: unmatched flow + review queue take over.
            logger.warning("Gemini intent call failed (%s) — treating as unmatched", exc)
            return None
        if label not in _LABELS or label == "unknown":
            return None
        return Intent(label)

    def _generate_label(self, text: str) -> str:
        body = {
            "system_instruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "responseSchema": {"type": "STRING", "enum": _LABELS},
            },
        }
        # Classification needs no chain-of-thought; turning thinking off keeps
        # the reply well under the webhook's time budget.
        if self._model.startswith("gemini-2.5"):
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}

        started = time.monotonic()
        with httpx.Client(timeout=self._timeout, transport=self._transport) as http:
            response = http.post(
                f"{GEMINI_BASE}/models/{self._model}:generateContent",
                headers={"x-goog-api-key": self._api_key},
                json=body,
            ).raise_for_status()
        data = response.json()
        raw = data["candidates"][0]["content"]["parts"][0]["text"]
        label = json.loads(raw)  # responseSchema makes this a JSON string
        logger.info(
            "Gemini intent: %s (%.0f ms)", label, (time.monotonic() - started) * 1000
        )
        return label


class HybridClassifier(IntentClassifier):
    """Rules first (free, instant, deterministic); LLM only on a rules miss."""

    def __init__(self, rules: IntentClassifier, llm: IntentClassifier):
        self._rules = rules
        self._llm = llm

    def classify(self, text: str) -> Intent | None:
        intent = self._rules.classify(text)
        if intent is not None:
            return intent
        return self._llm.classify(text)
