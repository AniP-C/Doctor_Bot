"""Twilio adapter: implements MessagingChannel against the Twilio WhatsApp API.

Twilio addresses look like "whatsapp:+E164". We strip that prefix on the way in
and add it on the way out, so the rest of the app only ever deals with plain
E.164 numbers.

Interactive messages (Session 9): when an OutboundMessage carries options we
send a native WhatsApp list (4–10 choices) or quick-reply buttons (2–3),
via Twilio's Content API. Content templates are generic per *shape* — one
template per (kind, item count), with the body, titles and ids filled from
content variables at send time — so the whole app needs only a handful of
templates, created lazily on first use and reused forever after (looked up
by friendly_name, cached in memory).

If anything in that path fails (Content API hiccup, unsupported channel,
sandbox quirk), we fall back to the numbered-text rendering and the typed
digits keep working — patients never see an error. Tapped replies come back
with the row/button id in ButtonPayload/ListId, which parse_inbound exposes
as InboundMessage.interactive_id.
"""
import json
import logging

import httpx
from twilio.request_validator import RequestValidator
from twilio.rest import Client

from app.channels.base import (
    ChannelSendError,
    InboundMessage,
    MessagingChannel,
    Option,
    OutboundMessage,
)

logger = logging.getLogger(__name__)

WHATSAPP_PREFIX = "whatsapp:"
CONTENT_API = "https://content.twilio.com/v1/Content"

# WhatsApp interactive limits.
MAX_QUICK_ACTIONS = 3
MAX_LIST_ITEMS = 10
TITLE_LIMIT = 24        # list row title (buttons allow 20; we truncate to each)
BUTTON_TITLE_LIMIT = 20
DESCRIPTION_LIMIT = 72

LIST_BUTTON_LABEL = "Choose an option"

# Bump when the template structure changes — old templates stay on Twilio,
# new sends pick up the new shape under the new friendly_name.
_TEMPLATE_VERSION = "v1"


def _strip_prefix(addr: str) -> str:
    return addr[len(WHATSAPP_PREFIX):] if addr.startswith(WHATSAPP_PREFIX) else addr


def _add_prefix(addr: str) -> str:
    return addr if addr.startswith(WHATSAPP_PREFIX) else WHATSAPP_PREFIX + addr


def shape_for(options: list[Option]) -> tuple[str, int, bool] | None:
    """(kind, n, has_descriptions) for a renderable option set, else None."""
    n = len(options)
    if n == 0:
        return None
    has_desc = any(o.description for o in options)
    if n <= MAX_QUICK_ACTIONS and not has_desc:
        return ("quick", n, False)
    if n <= MAX_LIST_ITEMS:
        return ("list", n, has_desc)
    return None


def friendly_name(shape: tuple[str, int, bool]) -> str:
    kind, n, has_desc = shape
    suffix = "_desc" if has_desc else ""
    return f"clinicbot_{kind}_{n}{suffix}_{_TEMPLATE_VERSION}"


def build_content_payload(shape: tuple[str, int, bool]) -> dict:
    """The Content API create payload for one generic template shape.

    Everything message-specific ({{body}}, {{t_k}} titles, {{i_k}} ids,
    {{d_k}} descriptions) is a variable, filled per send — so one template
    serves every message of this shape. A twilio/text type rides along as
    the provider-side fallback for channels without interactive support.
    """
    kind, n, has_desc = shape
    if kind == "quick":
        types = {
            "twilio/quick-reply": {
                "body": "{{body}}",
                "actions": [
                    {"type": "QUICK_REPLY", "title": f"{{{{t_{k}}}}}", "id": f"{{{{i_{k}}}}}"}
                    for k in range(1, n + 1)
                ],
            },
            "twilio/text": {"body": "{{body}}"},
        }
    else:
        items = []
        for k in range(1, n + 1):
            item = {"id": f"{{{{i_{k}}}}}", "item": f"{{{{t_{k}}}}}"}
            if has_desc:
                item["description"] = f"{{{{d_{k}}}}}"
            items.append(item)
        types = {
            "twilio/list-picker": {
                "body": "{{body}}",
                "button": LIST_BUTTON_LABEL,
                "items": items,
            },
            "twilio/text": {"body": "{{body}}"},
        }

    variables = {"body": "Menu"}
    for k in range(1, n + 1):
        variables[f"t_{k}"] = f"Option {k}"
        variables[f"i_{k}"] = str(k)
        if kind == "list" and has_desc:
            variables[f"d_{k}"] = ""

    return {
        "friendly_name": friendly_name(shape),
        "language": "en",
        "variables": variables,
        "types": types,
    }


def content_variables(
    text: str, options: list[Option], shape: tuple[str, int, bool]
) -> dict[str, str]:
    """Per-send variable values matching build_content_payload's placeholders."""
    kind, _, has_desc = shape
    title_limit = BUTTON_TITLE_LIMIT if kind == "quick" else TITLE_LIMIT
    values = {"body": text}
    for k, option in enumerate(options, start=1):
        values[f"t_{k}"] = option.title[:title_limit]
        values[f"i_{k}"] = option.id
        if kind == "list" and has_desc:
            values[f"d_{k}"] = (option.description or "")[:DESCRIPTION_LIMIT]
    return values


class TwilioChannel(MessagingChannel):
    name = "twilio"

    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        from_number: str,
        *,
        interactive: bool = True,
    ):
        self._from = _add_prefix(from_number)
        self._auth = (account_sid, auth_token)
        self._client = Client(account_sid, auth_token)
        self._validator = RequestValidator(auth_token)
        self._interactive = interactive
        self._content_sids: dict[str, str] = {}
        self._content_synced = False

    def parse_inbound(self, payload: dict) -> InboundMessage:
        num_media = int(payload.get("NumMedia", "0") or "0")
        media_urls = [
            payload[f"MediaUrl{i}"]
            for i in range(num_media)
            if payload.get(f"MediaUrl{i}")
        ]
        # A tapped quick-reply button arrives with ButtonPayload, a tapped
        # list row with ListId — both carry the Option.id we sent.
        interactive_id = (
            payload.get("ButtonPayload") or payload.get("ListId") or ""
        ).strip() or None
        return InboundMessage(
            channel=self.name,
            sender=_strip_prefix(payload.get("From", "")),
            text=(payload.get("Body") or "").strip(),
            message_id=payload.get("MessageSid", ""),
            recipient=_strip_prefix(payload.get("To", "")),
            media_urls=media_urls,
            interactive_id=interactive_id,
            raw=payload,
        )

    def send(self, message: OutboundMessage) -> str:
        if message.template_name:
            # Twilio templates are Content API entries with their own
            # provisioning/approval flow, distinct from Meta's; the app is
            # built against CHANNEL_PROVIDER=meta for the template-send
            # pass. Fail loud rather than silently sending the wrong thing
            # (or nothing) for a message meant to reach a closed-window patient.
            raise ChannelSendError(
                "Template sends are not implemented on the Twilio adapter "
                "(switch CHANNEL_PROVIDER=meta, or add Twilio Content API "
                "template support here)."
            )
        if message.options and self._interactive:
            try:
                return self._send_interactive(message)
            except Exception:
                logger.warning(
                    "Interactive send to %s failed — falling back to plain text",
                    message.to,
                    exc_info=True,
                )
        kwargs = {}
        if message.media_urls:
            kwargs["media_url"] = message.media_urls
        sent = self._client.messages.create(
            from_=self._from,
            to=_add_prefix(message.to),
            body=message.as_plain_text(),
            **kwargs,
        )
        logger.info("Sent text %s to %s", sent.sid, message.to)
        return sent.sid

    def verify_signature(self, *, url: str, params: dict, signature: str) -> bool:
        return self._validator.validate(url, params, signature)

    # --- interactive plumbing -------------------------------------------------

    def _send_interactive(self, message: OutboundMessage) -> str:
        shape = shape_for(message.options)
        if shape is None:
            raise ValueError(f"{len(message.options)} options fit no interactive shape")
        sid = self._content_sid_for(shape)
        variables = content_variables(message.text, message.options, shape)
        sent = self._client.messages.create(
            from_=self._from,
            to=_add_prefix(message.to),
            content_sid=sid,
            content_variables=json.dumps(variables),
        )
        logger.info(
            "Sent interactive %s (%s×%d) to %s", sent.sid, shape[0], shape[1], message.to
        )
        return sent.sid

    def _content_sid_for(self, shape: tuple[str, int, bool]) -> str:
        name = friendly_name(shape)
        if name in self._content_sids:
            return self._content_sids[name]
        if not self._content_synced:
            self._sync_content_cache()
            if name in self._content_sids:
                return self._content_sids[name]
        sid = self._create_content(shape)
        self._content_sids[name] = sid
        return sid

    def _sync_content_cache(self) -> None:
        """Load previously created clinicbot templates (survives restarts)."""
        url = f"{CONTENT_API}?PageSize=100"
        with httpx.Client(auth=self._auth, timeout=15) as http:
            while url:
                data = http.get(url).raise_for_status().json()
                for content in data.get("contents", []):
                    fname = content.get("friendly_name") or ""
                    if fname.startswith("clinicbot_"):
                        self._content_sids.setdefault(fname, content["sid"])
                url = (data.get("meta") or {}).get("next_page_url")
        self._content_synced = True
        logger.info("Content template cache: %d entries", len(self._content_sids))

    def _create_content(self, shape: tuple[str, int, bool]) -> str:
        payload = build_content_payload(shape)
        with httpx.Client(auth=self._auth, timeout=15) as http:
            data = http.post(CONTENT_API, json=payload).raise_for_status().json()
        logger.info("Created content template %s (%s)", payload["friendly_name"], data["sid"])
        return data["sid"]
