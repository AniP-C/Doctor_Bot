"""Returns the configured channel adapter.

This is the single place that knows which provider is active. When you migrate
to Meta Cloud API for v1, you add a MetaCloudChannel branch here and flip
CHANNEL_PROVIDER — no business logic changes.
"""
from functools import lru_cache

from app.channels.base import MessagingChannel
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
    # v1:
    # if provider == "meta":
    #     return MetaCloudChannel(...)
    raise ValueError(f"Unknown CHANNEL_PROVIDER: {settings.channel_provider!r}")
