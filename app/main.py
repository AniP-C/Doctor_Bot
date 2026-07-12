"""FastAPI app.

Flow: Twilio POSTs an inbound message -> we (optionally) verify the signature
-> normalize it via the channel adapter -> hand it to the business logic
handler -> the handler replies through the same adapter.

The reply is sent via the REST API (channel.send), so the webhook itself
returns an empty TwiML document.
"""
import logging

from fastapi import FastAPI, HTTPException, Request, Response

from app.channels.factory import get_channel
from app.config import settings
from app.handlers.identity import handle_message

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("clinic-bot")

app = FastAPI(title="Clinic WhatsApp Assistant")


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
