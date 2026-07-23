"""Two-step Google Review flow (star-rating version).

3 hours after staff mark a visit complete (app.internal_api
complete_appointment_endpoint), a ScheduledReminder(kind="review_request")
fires. app.scheduling.engine sends step 1 ONLY if the patient's 24h reply
window is open at that moment (asking for a review isn't worth a paid
template); if the window is closed the ask waits in
review_requests(status=awaiting_staff) for a manual dashboard trigger once
the patient messages again.

Step 1 (this module builds it, engine.py sends it): "How was your visit?"
with a tappable 1–5 star list (renders as a native WhatsApp list; >3 options
can't be reply buttons).

Step 2 (this module resolves it, on the star tap) — the link is gated so only
a delighted patient is ever pointed at the PUBLIC Google review page:
- 5★     -> the clinic's Google review link
- 4★     -> a warm thank-you, NO link (good, but not link-worthy per the
            clinic's rule), no escalation
- 1–3★   -> a private thank-you, NO link, and the concern is routed into the
            existing Reception inbox (with the star count) so staff follow up
            directly instead of it becoming a public review
"""
import logging
import uuid

from sqlalchemy.orm import Session

from app.channels.base import Option
from app.models import Clinic
from app.repositories import clinic_profiles, reception, review_requests
from app.timeutil import utcnow

logger = logging.getLogger(__name__)

# Star tap ids: review:5 .. review:1. Legacy ids from the 3-option version
# still resolve (an ask sent before this deploy can be answered after it).
_STAR_PREFIX = "review:"
_LEGACY_STARS = {"review:good": 5, "review:mid": 3, "review:bad": 1}

STEP1_TEXT = "How was your visit today? Tap a rating:"

POSITIVE_WITH_LINK = (
    "Thank you so much! 🙏 If you have a moment, a 5-star Google review "
    "really helps other patients find us: {url}"
)
POSITIVE_NO_LINK = "Thank you so much! 🙏 We're glad you had a great visit."
FOUR_STAR_ACK = "Thank you for the feedback! 🙏 We're glad your visit went well."
NEGATIVE_ACK = (
    "Thank you for telling us — we've let our team know so they can follow up "
    "with you directly."
)
NEGATIVE_RECEPTION_NOTE = (
    "Patient rated their recent visit {stars}/5 in the automated post-visit "
    "check-in. Please follow up."
)


def step1_options() -> list[Option]:
    return [
        Option("review:5", "⭐⭐⭐⭐⭐ Excellent"),
        Option("review:4", "⭐⭐⭐⭐ Good"),
        Option("review:3", "⭐⭐⭐ Okay"),
        Option("review:2", "⭐⭐ Poor"),
        Option("review:1", "⭐ Very poor"),
    ]


def _stars_from_tap(interactive_id: str | None) -> int | None:
    if not interactive_id:
        return None
    if interactive_id in _LEGACY_STARS:
        return _LEGACY_STARS[interactive_id]
    if interactive_id.startswith(_STAR_PREFIX):
        raw = interactive_id[len(_STAR_PREFIX):]
        if raw.isdigit() and 1 <= int(raw) <= 5:
            return int(raw)
    return None


def try_record_review_tap(
    session: Session, *, clinic: Clinic, patient_id: uuid.UUID, interactive_id: str | None
) -> str | None:
    """If `interactive_id` is a step-1 star tap, resolve it and return the
    reply text; otherwise None so the router falls through to normal routing."""
    stars = _stars_from_tap(interactive_id)
    if stars is None:
        return None

    pending = review_requests.latest_step1_sent_for_patient(
        session, clinic_id=clinic.id, patient_id=patient_id
    )
    now = utcnow()

    if stars == 5:
        # Only a 5-star rating is ever pointed at the public review page.
        if pending is not None:
            review_requests.mark_resolved(session, pending, status="positive", when=now)
        profile = clinic_profiles.get_profile(session, clinic_id=clinic.id)
        url = profile.google_review_url if profile else None
        if not url:
            logger.warning(
                "5-star review tap for clinic %s but no google_review_url is "
                "set (scripts/set_google_review_url.py) — sending thanks only",
                clinic.id,
            )
            return POSITIVE_NO_LINK
        return POSITIVE_WITH_LINK.format(url=url)

    if stars == 4:
        # Good but below the clinic's bar for a public-review ask — thank
        # them warmly, no link, no staff escalation.
        if pending is not None:
            review_requests.mark_resolved(session, pending, status="positive", when=now)
        return FOUR_STAR_ACK

    # 1–3 stars: never the link; route to reception for a direct follow-up.
    if pending is not None:
        review_requests.mark_resolved(session, pending, status="negative", when=now)
    reception.create(
        session, clinic_id=clinic.id, patient_id=patient_id,
        text=NEGATIVE_RECEPTION_NOTE.format(stars=stars),
    )
    return NEGATIVE_ACK
