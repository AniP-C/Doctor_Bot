"""The [ref:source-campaign] parser (Session 2)."""
from app.handlers.source_token import parse_source_token


def test_qr_reception_token():
    token = parse_source_token("Hi Dr Mehra [ref:qr-reception]")
    assert token.source == "qr"
    assert token.campaign == "reception"
    assert token.cleaned_text == "Hi Dr Mehra"


def test_token_only_message():
    token = parse_source_token("[ref:web-booking]")
    assert token.source == "web"
    assert token.campaign == "booking"
    assert token.cleaned_text == ""


def test_multi_segment_campaign():
    token = parse_source_token("Hello [ref:qr-eyecamp-nov]")
    assert token.source == "qr"
    assert token.campaign == "eyecamp-nov"


def test_source_only_token():
    token = parse_source_token("Hi [ref:qr]")
    assert token.source == "qr"
    assert token.campaign is None
    assert token.cleaned_text == "Hi"


def test_no_token():
    token = parse_source_token("Hello doctor")
    assert token.source is None and token.campaign is None
    assert token.cleaned_text == "Hello doctor"


def test_token_not_at_end_is_ignored():
    text = "start [ref:qr-x] and more words"
    token = parse_source_token(text)
    assert token.source is None and token.campaign is None
    assert token.cleaned_text == text


def test_surrounding_whitespace_and_source_case():
    token = parse_source_token("  Hi Dr Mehra [ref:QR-Reception]  ")
    assert token.source == "qr"           # source normalized
    assert token.campaign == "Reception"  # campaign kept verbatim
    assert token.cleaned_text == "Hi Dr Mehra"


def test_degenerate_tokens_treated_as_absent():
    assert parse_source_token("Hi [ref:---]").source is None
    assert parse_source_token("Hi [ref:---]").cleaned_text == "Hi"
    # `[ref:]` doesn't match the token shape at all → left as text.
    assert parse_source_token("[ref:]").source is None
    assert parse_source_token("").cleaned_text == ""
