"""Returns the configured channel adapter.

This is the single place that knows which provider is active. Flipping
CHANNEL_PROVIDER between "twilio" (POC) and "meta" (WhatsApp Cloud API, v1)
swaps the adapter here — no business logic changes.

`get_channel()` is the shared/default channel (from .env). `get_channel_for_
clinic()` layers per-clinic WhatsApp credentials on top: a clinic that has its
own Meta phone_number_id/access_token sends from ITS OWN number, while a clinic
without any override falls back to the shared channel — so single-number setups
behave exactly as before.
"""
from functools import lru_cache
from typing import TYPE_CHECKING

from app.channels.base import MessagingChannel
from app.channels.meta_channel import MetaCloudChannel
from app.channels.twilio_channel import TwilioChannel
from app.config import settings

if TYPE_CHECKING:
    from app.models import Clinic


@lru_cache
def get_channel() -> MessagingChannel:
    provider = settings.channel_provider.lower()
    if provider == "twilio":
        return TwilioChannel(
            account_sid=settings.twilio_account_sid,
            auth_token=settings.twilio_auth_token,
            from_number=settings.twilio_whatsapp_from,
            interactive=settings.interactive_buttons,
        )
    if provider == "meta":
        return MetaCloudChannel(
            access_token=settings.meta_access_token,
            phone_number_id=settings.meta_phone_number_id,
            app_secret=settings.meta_app_secret,
            verify_token=settings.meta_verify_token,
            api_version=settings.meta_api_version,
            interactive=settings.interactive_buttons,
        )
    raise ValueError(f"Unknown CHANNEL_PROVIDER: {settings.channel_provider!r}")


@lru_cache(maxsize=64)
def _meta_channel_for(phone_number_id: str, access_token: str) -> MetaCloudChannel:
    """Cached per (number, token) so we don't rebuild on every send. App secret
    and verify token stay global — all clinic numbers live under one Meta app."""
    return MetaCloudChannel(
        access_token=access_token,
        phone_number_id=phone_number_id,
        app_secret=settings.meta_app_secret,
        verify_token=settings.meta_verify_token,
        api_version=settings.meta_api_version,
        interactive=settings.interactive_buttons,
    )


def get_channel_for_clinic(
    clinic: "Clinic", *, fallback: MessagingChannel | None = None
) -> MessagingChannel:
    """The channel a given clinic sends through.

    - If the clinic has its own Meta credentials (and provider is meta), build a
      channel that sends from that clinic's own WhatsApp number.
    - Otherwise return `fallback` if one was supplied (the caller's injected
      channel — e.g. a test's FakeChannel, or the request's default), else the
      shared `get_channel()`.

    This keeps every existing caller/test working: a clinic with no override and
    a supplied fallback uses the fallback verbatim, so behavior is unchanged
    unless per-clinic credentials are actually configured.
    """
    provider = settings.channel_provider.lower()
    phone_number_id = getattr(clinic, "meta_phone_number_id", None)
    access_token = getattr(clinic, "meta_access_token", None)
    if provider == "meta" and (phone_number_id or access_token):
        return _meta_channel_for(
            phone_number_id or settings.meta_phone_number_id,
            access_token or settings.meta_access_token,
        )
    return fallback if fallback is not None else get_channel()
