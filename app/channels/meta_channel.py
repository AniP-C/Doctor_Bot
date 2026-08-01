"""Meta (WhatsApp Cloud API) adapter: implements MessagingChannel against
the Meta Graph API — the v1 provider that replaces the Twilio POC.

Addresses are plain digits on the wire (Meta's `wa_id` / `to` carry no "+"),
so we add "+" on the way in and strip it on the way out. The rest of the app
only ever sees E.164 with the leading "+", exactly as it did under Twilio.

Interactive messages (Session 9 parity): when an OutboundMessage carries
options we send a native WhatsApp reply-button message (2–3 choices, no
descriptions) or an interactive list (up to 10 rows). Unlike Twilio's Content
API this needs no pre-registered templates — the interactive payload is built
inline per send. If anything fails we fall back to numbered text so typed
digits keep working and patients never see an error.

Tapped replies come back as type=="interactive" with button_reply/list_reply
(or a legacy type=="button" for template quick-replies), and parse_inbound
exposes the tapped id as InboundMessage.interactive_id — the same menu digit
we sent, so a tap and a typed number take the identical code path.

Webhook shape differs from Twilio's form POST: Meta sends JSON with a nested
entry[].changes[].value structure that may carry several messages, or only
status receipts (which we ignore). messages_from_webhook() flattens that into
InboundMessage objects. Authenticity is an HMAC-SHA256 over the raw body
(X-Hub-Signature-256) using the App Secret — not Twilio's URL+params scheme —
so verification lives in verify_payload_signature(), called by the webhook.

Note on inbound media: Meta delivers a media *id*, not a fetchable URL — the
bytes need a second, access-token-authenticated Graph call. Nothing downstream
consumes inbound media today, so we surface the id in media_urls for
completeness and leave the authenticated download to a later session.

Templates (report-alert pass): an OutboundMessage with `template_name` set
sends a WhatsApp-approved message TEMPLATE — the one message type Meta allows
outside the 24h reply window ("Business-Initiated Conversation"). This adapter
only SENDS previously-approved templates; creating/approving them happens in
the Meta Business Manager, outside this codebase.
"""
import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone

import httpx

from app.channels.base import (
    ChannelSendError,
    InboundMessage,
    MessagingChannel,
    Option,
    OutboundMessage,
)

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.facebook.com"

# WhatsApp error codes meaning "you're outside the 24h window / no template".
# Free-form sends fail with these until the patient messages again or an
# approved template is used.
_WINDOW_ERROR_CODES = {131047, 131051, 131026, 131049}

# WhatsApp interactive limits (shared with the Twilio adapter's constants).
MAX_QUICK_ACTIONS = 3
MAX_LIST_ITEMS = 10
TITLE_LIMIT = 24         # list row title
BUTTON_TITLE_LIMIT = 20  # reply-button title
DESCRIPTION_LIMIT = 72   # list row description
LIST_BUTTON_LABEL = "Choose an option"  # ≤ 20 chars

# Inbound message types Meta delivers as media (msg[type] holds {"id", ...}).
_MEDIA_TYPES = ("image", "document", "audio", "video", "sticker")

# Rough image detection for outbound links: image → `image` message (inline
# preview), everything else → `document` (PDF reports, etc.).
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")


def _strip_plus(addr: str) -> str:
    return addr[1:] if addr.startswith("+") else addr


def _sent_at(timestamp) -> datetime | None:
    """Meta's per-message `timestamp` (epoch SECONDS, delivered as a string) as
    an aware UTC datetime. This is when the PATIENT hit send — it can be far
    behind delivery time when Meta replays a queued backlog. Anything
    unparseable → None (treated as "no send time known", never as stale)."""
    if timestamp is None:
        return None
    try:
        return datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
    except (TypeError, ValueError):
        logger.warning("Unparseable Meta message timestamp %r — ignoring", timestamp)
        return None


def _to_e164(addr: str) -> str:
    """Normalize a WhatsApp address to "+"+digits.

    Inbound `wa_id` is bare digits, but `metadata.display_phone_number` can
    arrive formatted ("+1 555-146-5426"). Reducing to digits and prefixing "+"
    yields a stable key for tenant lookup regardless of formatting.
    """
    digits = "".join(ch for ch in addr if ch.isdigit())
    return "+" + digits if digits else ""


def shape_for(options: list[Option]) -> tuple[str, int, bool] | None:
    """(kind, n, has_descriptions) for a renderable option set, else None.

    Mirrors the Twilio adapter: ≤3 plain choices → reply buttons, up to 10
    (or any with descriptions) → a list, more than 10 → not renderable.
    """
    n = len(options)
    if n == 0:
        return None
    has_desc = any(o.description for o in options)
    if n <= MAX_QUICK_ACTIONS and not has_desc:
        return ("button", n, False)
    if n <= MAX_LIST_ITEMS:
        return ("list", n, has_desc)
    return None


def build_interactive(text: str, options: list[Option], shape: tuple[str, int, bool]) -> dict:
    """The `interactive` object for a reply-button or list message.

    Titles/descriptions are truncated to WhatsApp's limits (never rejected),
    and empty descriptions are omitted — Meta 400s on a present-but-empty
    description field.
    """
    kind, _, has_desc = shape
    if kind == "button":
        return {
            "type": "button",
            "body": {"text": text},
            "action": {
                "buttons": [
                    {
                        "type": "reply",
                        "reply": {"id": o.id, "title": o.title[:BUTTON_TITLE_LIMIT]},
                    }
                    for o in options
                ]
            },
        }
    rows = []
    for o in options:
        row = {"id": o.id, "title": o.title[:TITLE_LIMIT]}
        if has_desc and o.description:
            row["description"] = o.description[:DESCRIPTION_LIMIT]
        rows.append(row)
    return {
        "type": "list",
        "body": {"text": text},
        "action": {"button": LIST_BUTTON_LABEL, "sections": [{"rows": rows}]},
    }


class MetaCloudChannel(MessagingChannel):
    name = "meta"

    def __init__(
        self,
        access_token: str,
        phone_number_id: str,
        *,
        app_secret: str = "",
        verify_token: str = "",
        api_version: str = "v21.0",
        interactive: bool = True,
    ):
        self._token = access_token
        self._phone_number_id = phone_number_id
        self._app_secret = app_secret
        self._verify_token = verify_token
        self._interactive = interactive
        self._messages_url = (
            f"{GRAPH_BASE}/{api_version}/{phone_number_id}/messages"
        )

    # --- inbound --------------------------------------------------------------

    def messages_from_webhook(self, payload: dict) -> list[InboundMessage]:
        """Flatten a raw Meta webhook body into InboundMessage objects.

        A single POST may batch several messages across entries/changes, or
        carry only `statuses` (delivery/read receipts) — which we skip. Each
        real message is normalized via parse_inbound.
        """
        out: list[InboundMessage] = []
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                metadata = value.get("metadata", {})
                for message in value.get("messages", []):
                    out.append(
                        self.parse_inbound({"message": message, "metadata": metadata})
                    )
        return out

    def parse_inbound(self, payload: dict) -> InboundMessage:
        """Normalize one Meta message into an InboundMessage.

        `payload` = {"message": <messages[] entry>, "metadata": <value.metadata>}.
        messages_from_webhook builds these wrappers; tests can pass one directly.
        """
        message = payload.get("message", {})
        metadata = payload.get("metadata", {})
        msg_type = message.get("type", "")

        text = ""
        interactive_id = None
        media_urls: list[str] = []

        if msg_type == "text":
            text = (message.get("text", {}).get("body") or "").strip()
        elif msg_type == "interactive":
            interactive = message.get("interactive", {})
            reply = (
                interactive.get("button_reply")
                or interactive.get("list_reply")
                or {}
            )
            interactive_id = (reply.get("id") or "").strip() or None
            text = (reply.get("title") or "").strip()
        elif msg_type == "button":
            # Legacy template quick-reply: payload carries the id, text the label.
            button = message.get("button", {})
            interactive_id = (button.get("payload") or "").strip() or None
            text = (button.get("text") or "").strip()
        elif msg_type in _MEDIA_TYPES:
            media = message.get(msg_type, {})
            text = (media.get("caption") or "").strip()
            media_id = media.get("id")
            if media_id:
                media_urls = [media_id]

        return InboundMessage(
            channel=self.name,
            sender=_to_e164(message.get("from", "")),
            text=text,
            message_id=message.get("id", ""),
            recipient=_to_e164(metadata.get("display_phone_number", "")),
            media_urls=media_urls,
            interactive_id=interactive_id,
            sent_at=_sent_at(message.get("timestamp")),
            raw=payload,
        )

    # --- outbound -------------------------------------------------------------

    def send(self, message: OutboundMessage) -> str:
        # A template takes over the send entirely — it's the one thing that
        # reaches a patient outside the 24h window, so there is no interactive/
        # media/text fallback here: if the template call fails, the caller
        # needs to know (raised as ChannelSendError), not see it silently
        # swapped for a free-form send that WhatsApp will just reject anyway.
        if message.template_name:
            return self._send_template(message)
        if message.options and self._interactive:
            try:
                return self._send_interactive(message)
            except ChannelSendError:
                # The Graph API rejected the send itself (bad recipient, closed
                # 24h window, number still in dev mode, …). A plain-text retry to
                # the same recipient fails identically, so don't double the API
                # calls and error logs — let the caller handle it once.
                raise
            except Exception:
                # A LOCAL, interactive-specific failure (e.g. options fit no
                # WhatsApp shape): plain numbered text is the correct fallback so
                # typed digits still work and the patient never sees an error.
                logger.warning(
                    "Interactive send to %s failed — falling back to plain text",
                    message.to,
                    exc_info=True,
                )
        if message.media_urls:
            return self._send_media(message)
        return self._send_text(message.to, message.as_plain_text())

    def _send_template(self, message: OutboundMessage) -> str:
        template: dict = {
            "name": message.template_name,
            "language": {"code": message.template_language},
        }
        if message.template_body_params:
            template["components"] = [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": p} for p in message.template_body_params
                    ],
                }
            ]
        sid = self._post(
            {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": _strip_plus(message.to),
                "type": "template",
                "template": template,
            }
        )
        logger.info("Sent template %s to %s", message.template_name, message.to)
        return sid

    def _send_text(self, to: str, body: str) -> str:
        return self._post(
            {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": _strip_plus(to),
                "type": "text",
                "text": {"preview_url": False, "body": body},
            }
        )

    def _send_interactive(self, message: OutboundMessage) -> str:
        shape = shape_for(message.options)
        if shape is None:
            raise ValueError(f"{len(message.options)} options fit no interactive shape")
        sid = self._post(
            {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": _strip_plus(message.to),
                "type": "interactive",
                "interactive": build_interactive(message.text, message.options, shape),
            }
        )
        logger.info("Sent interactive %s (%s×%d) to %s", sid, shape[0], shape[1], message.to)
        return sid

    def _send_media(self, message: OutboundMessage) -> str:
        """Meta carries one media per message. Send the text as the first
        media's caption; any extra media follow as separate uncaptioned
        messages. Returns the first message id (parity with Twilio's send)."""
        first_id = ""
        for i, url in enumerate(message.media_urls):
            kind = "image" if url.lower().endswith(_IMAGE_EXTS) else "document"
            media: dict = {"link": url}
            if i == 0 and message.text:
                media["caption"] = message.text
            sid = self._post(
                {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": _strip_plus(message.to),
                    "type": kind,
                    kind: media,
                }
            )
            if i == 0:
                first_id = sid
        return first_id

    def _post(self, body: dict) -> str:
        """POST to the Graph messages endpoint; return the sent message id.

        On a Graph error we parse Meta's `error` object and raise a
        provider-neutral ChannelSendError carrying its code/message — the raw
        body is otherwise lost by raise_for_status, which makes failures
        undebuggable and gives callers nothing to show staff.
        """
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            with httpx.Client(timeout=15) as http:
                resp = http.post(self._messages_url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise ChannelSendError(f"WhatsApp request failed: {exc}") from exc

        if resp.status_code >= 400:
            try:
                error = resp.json().get("error", {}) or {}
            except ValueError:
                error = {"message": resp.text[:300]}
            code = error.get("code")
            message = error.get("message") or "Unknown WhatsApp API error"
            detail = (error.get("error_data") or {}).get("details")
            full = f"{message}{f' — {detail}' if detail else ''}"
            logger.error(
                "Graph send failed (%s, code=%s) to %s: %s",
                resp.status_code, code, body.get("to"), full,
            )
            raise ChannelSendError(
                full,
                code=code,
                status_code=resp.status_code,
                needs_template=code in _WINDOW_ERROR_CODES,
            )

        data = resp.json()
        message_id = (data.get("messages") or [{}])[0].get("id", "")
        logger.info("Sent message %s to %s", message_id, body.get("to"))
        return message_id

    # --- webhook auth ---------------------------------------------------------

    def verify_challenge(self, mode: str, token: str, challenge: str) -> str | None:
        """GET webhook verification: echo the challenge iff the token matches."""
        if mode == "subscribe" and token and token == self._verify_token:
            return challenge
        return None

    def verify_payload_signature(self, raw_body: bytes, signature_header: str) -> bool:
        """POST webhook authenticity: HMAC-SHA256 of the raw body under the
        App Secret, compared to the X-Hub-Signature-256 header.

        No App Secret configured → cannot verify; allow through but warn. Keep
        the App Secret set in production so this fails closed on tampering.
        """
        if not self._app_secret:
            logger.warning("META_APP_SECRET unset — skipping webhook signature check")
            return True
        return hub_signature_valid(raw_body, signature_header, self._app_secret)


def hub_signature_valid(raw_body: bytes, signature_header: str, app_secret: str) -> bool:
    """True iff X-Hub-Signature-256 matches HMAC-SHA256(app_secret, raw_body).

    Standalone so the webhook can verify against a PER-CLINIC app secret (a
    clinic on its own Meta app) — Meta signs each app's webhooks with that
    app's secret. Empty secret → False (the caller decides any fallback)."""
    if not app_secret:
        return False
    if not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.split("=", 1)[1])


def recipient_number_from_payload(payload: dict) -> str | None:
    """The clinic-side WhatsApp number a webhook was delivered to (E.164),
    read from the first message's metadata — used to pick which clinic's app
    secret / verify token applies before we trust the body."""
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            metadata = change.get("value", {}).get("metadata", {})
            number = metadata.get("display_phone_number")
            if number:
                return _to_e164(number)
    return None
