"""FastAPI app.

Flow: Twilio POSTs an inbound message -> we (optionally) verify the signature
-> normalize it via the channel adapter -> hand it to the business logic
handler -> the handler replies through the same adapter.

The reply is sent via the REST API (channel.send), so the webhook itself
returns an empty TwiML document.
"""
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.channels.factory import get_channel
from app.channels.meta_channel import (
    MetaCloudChannel,
    hub_signature_valid,
    recipient_number_from_payload,
)
from app.config import settings
from app.db import get_session_factory
from app.handlers.router import handle_message
from app.inbound_guard import should_process
from app.log_setup import setup_logging
from app.repositories import clinics

setup_logging()
logger = logging.getLogger("clinic-bot")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start the reminder poller with the web process (Session 7).

    ADR: APScheduler in-process — see app/config.py + docs/architecture.md.
    max_instances=1 + coalesce means overlapping/missed ticks collapse into
    one run, which together with status-gating keeps sends idempotent.
    """
    scheduler = None
    if settings.scheduler_enabled:
        from apscheduler.schedulers.background import BackgroundScheduler

        from app.scheduling.engine import send_due_reminders

        scheduler = BackgroundScheduler(timezone="UTC")
        scheduler.add_job(
            send_due_reminders,
            "interval",
            seconds=settings.reminder_poll_seconds,
            max_instances=1,
            coalesce=True,
        )
        scheduler.start()
        logger.info(
            "Reminder scheduler running (every %ss)", settings.reminder_poll_seconds
        )
    yield
    if scheduler is not None:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Clinic WhatsApp Assistant", lifespan=lifespan)

from app.internal_api import MEDIA_DIR, router as internal_router  # noqa: E402

app.include_router(internal_router)

# Staff dashboard (Session 9): one static page; all data comes from the
# token-authed /internal API, so serving the shell itself is harmless.
_STATIC_DIR = Path(__file__).parent / "static"


@app.get("/dashboard", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(_STATIC_DIR / "dashboard.html")


# Report files staff send to patients. Unguessable UUID names stand in for
# auth here because WhatsApp (Meta) must fetch these URLs anonymously.
MEDIA_DIR.mkdir(exist_ok=True)
app.mount("/media", StaticFiles(directory=MEDIA_DIR), name="media")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "channel": settings.channel_provider}


@app.post("/webhook/twilio")
async def twilio_webhook(request: Request) -> Response:
    channel = get_channel()

    form = await request.form()
    params = {k: str(v) for k, v in form.items()}

    if settings.validate_twilio_signature:
        signature = request.headers.get("X-Twilio-Signature", "")
        base = settings.public_base_url.rstrip("/") if settings.public_base_url else ""
        url = f"{base}{request.url.path}" if base else str(request.url)
        if not channel.verify_signature(url=url, params=params, signature=signature):
            logger.warning("Rejected webhook: invalid Twilio signature")
            raise HTTPException(status_code=403, detail="Invalid signature")

    inbound = channel.parse_inbound(params)
    # Twilio carries no send time, so only the duplicate check can bite here.
    if not should_process(inbound):
        return Response(content="<Response></Response>", media_type="application/xml")
    # Ids only — no message body. Bodies can carry health-adjacent content
    # and un-stripped [ref:…] tokens; they don't belong in display logs.
    logger.info("Inbound %s from %s", inbound.message_id, inbound.sender)

    try:
        handle_message(channel, inbound)
    except Exception:
        logger.exception("Handler failed for message %s", inbound.message_id)

    # Reply already sent via REST; acknowledge with empty TwiML.
    return Response(content="<Response></Response>", media_type="application/xml")


def _meta_channel() -> MetaCloudChannel:
    """The active channel, guaranteed to be the Meta adapter.

    Guards the /webhook/meta routes so they only run when CHANNEL_PROVIDER=meta
    (otherwise the Meta-specific methods below don't exist on the channel).
    """
    channel = get_channel()
    if not isinstance(channel, MetaCloudChannel):
        raise HTTPException(
            status_code=404, detail="Meta channel not active (set CHANNEL_PROVIDER=meta)"
        )
    return channel


@app.get("/webhook/meta")
async def meta_verify(request: Request) -> Response:
    """Meta webhook subscription handshake: echo hub.challenge iff the
    verify_token matches. Accepts the global token OR any clinic's own verify
    token, so a clinic on its own Meta app can complete its own handshake."""
    _meta_channel()  # guard: only when CHANNEL_PROVIDER=meta
    params = request.query_params
    mode = params.get("hub.mode", "")
    token = params.get("hub.verify_token", "")
    challenge = params.get("hub.challenge", "")
    if mode == "subscribe" and token:
        if token == settings.meta_verify_token:
            return PlainTextResponse(challenge)
        with get_session_factory()() as session:
            if clinics.get_clinic_by_verify_token(session, token) is not None:
                return PlainTextResponse(challenge)
    logger.warning("Rejected Meta webhook verification: bad mode/token")
    raise HTTPException(status_code=403, detail="Verification failed")


def _verify_inbound_signature(raw: bytes, signature: str, payload: dict) -> bool:
    """Verify the inbound webhook signature against the RIGHT app secret.

    Meta signs each app's webhooks with that app's App Secret. We resolve which
    clinic the message was sent to (from the payload's recipient number): if that
    clinic is on its OWN Meta app, we verify against THAT clinic's secret only
    (a number on its own app must be signed by its own app — the global secret
    is not accepted for it); otherwise we verify against the global secret. No
    secret configured at all → cannot verify; allow through but warn (mirrors the
    old behavior)."""
    number = recipient_number_from_payload(payload)
    clinic_secret = None
    if number:
        with get_session_factory()() as session:
            clinic = clinics.get_clinic_by_whatsapp_number(session, number)
        if clinic is not None:
            clinic_secret = clinic.meta_app_secret
    secret = clinic_secret or settings.meta_app_secret
    if not secret:
        logger.warning("No app secret configured — skipping webhook signature check")
        return True
    return hub_signature_valid(raw, signature, secret)


@app.post("/webhook/meta")
async def meta_webhook(request: Request) -> dict:
    channel = _meta_channel()

    # Signature is HMAC over the EXACT raw bytes — read the body before parsing.
    raw = await request.body()
    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Malformed JSON")

    # Parse-then-verify: we read the (untrusted) payload only to learn WHICH
    # clinic's app secret to check the signature against; nothing is acted on
    # until the signature passes.
    if settings.validate_meta_signature:
        signature = request.headers.get("X-Hub-Signature-256", "")
        if not _verify_inbound_signature(raw, signature, payload):
            logger.warning("Rejected Meta webhook: invalid signature")
            raise HTTPException(status_code=403, detail="Invalid signature")

    # One POST may batch several messages, or be a status-only receipt (skipped).
    for inbound in channel.messages_from_webhook(payload):
        # Drop replayed backlog and duplicate deliveries BEFORE any work — see
        # app/inbound_guard.py for why Meta sends both.
        if not should_process(inbound):
            continue
        logger.info("Inbound %s from %s", inbound.message_id, inbound.sender)
        try:
            handle_message(channel, inbound)
        except Exception:
            logger.exception("Handler failed for message %s", inbound.message_id)

    # Meta only needs a 2xx; anything else makes it retry the delivery.
    return {"status": "received"}
