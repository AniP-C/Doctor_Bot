"""Intent classification. get_intent_classifier() is the single place that
knows which implementation is active — mirrors app/channels/factory.py.

Since Session 9: rules always run first; when GEMINI_API_KEY is set, a
Gemini call backs them up on misses (HybridClassifier). Without a key the
behavior is exactly the old rules-only v1.
"""
from functools import lru_cache

from app.config import settings
from app.intent.base import Intent, IntentClassifier
from app.intent.rules import RuleBasedClassifier

__all__ = ["Intent", "IntentClassifier", "RuleBasedClassifier", "get_intent_classifier"]


@lru_cache
def get_intent_classifier() -> IntentClassifier:
    rules = RuleBasedClassifier()
    if settings.gemini_api_key:
        from app.intent.llm import GeminiIntentClassifier, HybridClassifier

        return HybridClassifier(
            rules,
            GeminiIntentClassifier(
                settings.gemini_api_key,
                settings.gemini_model,
                timeout_seconds=settings.intent_llm_timeout_seconds,
            ),
        )
    return rules
