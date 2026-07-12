"""Parse the `[ref:source-campaign]` attribution token (Session 2).

QR posters and website links prefill the patient's first message with a
trailing token, e.g. "Hi Dr Mehra [ref:qr-reception]". Encoding:
the first hyphen-separated segment is the source ("qr" | "web"), everything
after the first hyphen is the campaign ("reception", "eyecamp-nov", ...).
A token with no hyphen is source-only; campaign stays None.

Rules that matter downstream:
- The token is stripped from any text that gets displayed, echoed, or
  logged. The verbatim original survives only in debugging/evidence fields
  (InboundMessage.raw, ConsentRecord.raw_context).
- Attribution is best-effort: an unparseable token is treated as absent,
  never an error a patient can see.
"""
import re
from dataclasses import dataclass

# Anchored to the end of the (stripped) message, per the session spec.
_TOKEN_RE = re.compile(r"\[ref:([\w-]+)\]$")


@dataclass(frozen=True)
class SourceToken:
    source: str | None       # "qr" | "web" (stored verbatim; not validated in v1)
    campaign: str | None     # e.g. "reception", "eyecamp-nov"
    cleaned_text: str        # message text with the token removed


def parse_source_token(text: str) -> SourceToken:
    stripped = (text or "").strip()
    match = _TOKEN_RE.search(stripped)
    if match is None:
        return SourceToken(source=None, campaign=None, cleaned_text=stripped)

    cleaned = stripped[: match.start()].strip()
    value = match.group(1).strip("-")
    if not value:
        return SourceToken(source=None, campaign=None, cleaned_text=cleaned)

    source, _, campaign = value.partition("-")
    return SourceToken(
        source=source.lower(),
        campaign=campaign or None,
        cleaned_text=cleaned,
    )
