"""Report delivery via WhatsApp template (24h-window-closed pass).

When staff upload a report while a patient's reply window is closed,
app.internal_api.notify_report_ready sends the approved `report_template_name`
template (a "your report is ready, tap below" message with a quick-reply
button) and records a PendingReportDelivery row instead of trying — and
failing — a free-form send.

The template's button payload MUST be configured in the Meta Business
Manager to match REPORT_BUTTON_PAYLOAD below exactly, or the tap won't route
here. When the patient taps it, the tap itself reopens the 24h window, and
this module replies immediately with a free-form Media Message carrying the
actual file (or the plain "ready" text if no file was ever attached).
"""
import logging
import uuid

from sqlalchemy.orm import Session

from app.config import settings
from app.repositories import pending_reports
from app.timeutil import utcnow

logger = logging.getLogger(__name__)

# Must match the quick-reply button payload configured on the approved
# report_template_name template in the Meta Business Manager.
REPORT_BUTTON_PAYLOAD = "SEND_REPORT_HERE"

REPORT_FILE_CAPTION = "Your report is attached. Please contact the clinic if you have any questions."
REPORT_READY_TEXT = "Your report is ready. Please visit or contact the clinic to collect it."
NO_PENDING_REPORT_TEXT = "No report is waiting right now — please contact reception."


def try_deliver_report(
    session: Session, *, clinic_id: uuid.UUID, patient_id: uuid.UUID, interactive_id: str | None
) -> tuple[str, list[str]] | None:
    """If `interactive_id` is the report-template's button tap, resolve the
    patient's pending upload and return (reply_text, media_urls) — media_urls
    is empty when the original notice had no file attached. Returns None if
    this tap isn't the report button at all (so the router falls through to
    normal routing)."""
    if interactive_id != REPORT_BUTTON_PAYLOAD:
        return None

    pending = pending_reports.latest_pending_for_patient(
        session, clinic_id=clinic_id, patient_id=patient_id
    )
    if pending is None:
        return NO_PENDING_REPORT_TEXT, []

    pending_reports.mark_delivered(session, pending, when=utcnow())
    if pending.stored_filename:
        base = settings.public_base_url.rstrip("/")
        if not base:
            logger.error(
                "PUBLIC_BASE_URL unset — cannot build a media URL for pending "
                "report %s; delivering the text-only notice instead",
                pending.id,
            )
            return REPORT_READY_TEXT, []
        return REPORT_FILE_CAPTION, [f"{base}/media/{pending.stored_filename}"]
    return REPORT_READY_TEXT, []
