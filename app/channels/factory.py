"""Returns the configured channel adapter.

This is the single place that knows which provider is active. Flipping
CHANNEL_PROVIDER between "twilio" (POC) and "meta" (WhatsApp Cloud API, v1)
swaps the adapter here — no business logic changes.
"""
from functools import lru_cache

from app.channels.base import MessagingChannel
from app.channels.meta_channel import MetaCloudChannel
from app.channels.twilio_channel import TwilioChannel
from app.config import settings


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
