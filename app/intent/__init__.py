"""Intent classification. get_intent_classifier() is the single place that
knows which implementation is active — mirrors app/channels/factory.py.
"""
from functools import lru_cache

from app.intent.base import Intent, IntentClassifier
from app.intent.rules import RuleBasedClassifier

__all__ = ["Intent", "IntentClassifier", "RuleBasedClassifier", "get_intent_classifier"]


@lru_cache
def get_intent_classifier() -> IntentClassifier:
    # v1: rules only. v2 (later phase): an LLMClassifier behind a config
    # switch — same interface, zero router changes, and per the master plan
    # it lives behind the guarded AI service boundary, never called raw.
    return RuleBasedClassifier()
