"""Session 9: Gemini intent fallback. No real network anywhere — httpx
MockTransport plays Gemini, including its failure modes. The contract under
test: label in → Intent out, everything abnormal → None (unmatched flow)."""
import json

import httpx
import pytest

from app.intent import Intent, RuleBasedClassifier, get_intent_classifier
from app.intent.llm import GeminiIntentClassifier, HybridClassifier


def _gemini_answering(label: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "generateContent" in str(request.url)
        body = json.loads(request.content)
        # Closed-set output is the safety property — the schema must be there.
        schema = body["generationConfig"]["responseSchema"]
        assert "unknown" in schema["enum"]
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(label)}]}}
                ]
            },
        )

    return httpx.MockTransport(handler)


def _gemini_failing(status: int = 500) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, json={}))


def _classifier(transport: httpx.MockTransport) -> GeminiIntentClassifier:
    return GeminiIntentClassifier("test-key", transport=transport)


def test_label_maps_to_intent():
    clf = _classifier(_gemini_answering("timings"))
    assert clf.classify("डॉक्टर की टाइमिंग क्या है") is Intent.TIMINGS


def test_unknown_label_maps_to_none():
    clf = _classifier(_gemini_answering("unknown"))
    assert clf.classify("mera report kab milega") is None


def test_unexpected_label_maps_to_none():
    clf = _classifier(_gemini_answering("diagnosis"))  # not in our enum
    assert clf.classify("anything") is None


def test_http_error_degrades_to_unmatched():
    clf = _classifier(_gemini_failing(500))
    assert clf.classify("doctor ki timing kya hai") is None


def test_timeout_degrades_to_unmatched():
    def handler(request):
        raise httpx.ConnectTimeout("simulated timeout")

    clf = _classifier(httpx.MockTransport(handler))
    assert clf.classify("kal aa sakta hu kya") is None


def test_empty_text_never_calls_the_api():
    def handler(request):  # pragma: no cover - the point is it never runs
        raise AssertionError("should not be called")

    clf = _classifier(httpx.MockTransport(handler))
    assert clf.classify("   ") is None


class _CountingLLM:
    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    def classify(self, text):
        self.calls += 1
        return self.answer


def test_hybrid_rules_hit_skips_llm():
    llm = _CountingLLM(Intent.SERVICES)
    hybrid = HybridClassifier(RuleBasedClassifier(), llm)
    assert hybrid.classify("what are your timings?") is Intent.TIMINGS
    assert llm.calls == 0


def test_hybrid_rules_miss_asks_llm():
    llm = _CountingLLM(Intent.BOOKING)
    hybrid = HybridClassifier(RuleBasedClassifier(), llm)
    assert hybrid.classify("kal subah aana hai doctor ke paas") is Intent.BOOKING
    assert llm.calls == 1


def test_factory_goes_hybrid_when_key_configured(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_api_key", "some-key")
    get_intent_classifier.cache_clear()
    try:
        assert isinstance(get_intent_classifier(), HybridClassifier)
    finally:
        get_intent_classifier.cache_clear()
