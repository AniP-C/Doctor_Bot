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
from app.channels.meta_channel import MetaCloudChannel
from app.config import settings
from app.handlers.router import handle_message
from app.log_setup import setup_logging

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
    verify_token matches the one we configured in the App dashboard."""
    channel = _meta_channel()
    params = request.query_params
    challenge = channel.verify_challenge(
        params.get("hub.mode", ""),
        params.get("hub.verify_token", ""),
        params.get("hub.challenge", ""),
    )
    if challenge is None:
        logger.warning("Rejected Meta webhook verification: bad mode/token")
        raise HTTPException(status_code=403, detail="Verification failed")
    return PlainTextResponse(challenge)


@app.post("/webhook/meta")
async def meta_webhook(request: Request) -> dict:
    channel = _meta_channel()

    # Signature is HMAC over the EXACT raw bytes — read the body before parsing.
    raw = await request.body()
    if settings.validate_meta_signature:
        signature = request.headers.get("X-Hub-Signature-256", "")
        if not channel.verify_payload_signature(raw, signature):
            logger.warning("Rejected Meta webhook: invalid signature")
            raise HTTPException(status_code=403, detail="Invalid signature")

    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Malformed JSON")

    # One POST may batch several messages, or be a status-only receipt (skipped).
    for inbound in channel.messages_from_webhook(payload):
        logger.info("Inbound %s from %s", inbound.message_id, inbound.sender)
        try:
            handle_message(channel, inbound)
        except Exception:
            logger.exception("Handler failed for message %s", inbound.message_id)

    # Meta only needs a 2xx; anything else makes it retry the delivery.
    return {"status": "received"}
