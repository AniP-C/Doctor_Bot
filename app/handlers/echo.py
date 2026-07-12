"""Slice 1 logic: echo whatever the patient sends.

This is the placeholder that proves the loop works. The next slice replaces
handle_message with: source-token parsing -> patient lookup -> menu router.
Note it only ever touches the MessagingChannel interface and neutral models.
"""
from app.channels.base import InboundMessage, MessagingChannel, OutboundMessage


def handle_message(channel: MessagingChannel, msg: InboundMessage) -> None:
    if msg.media_urls and not msg.text:
        reply = "Thanks - I received your attachment. (Media handling comes later.)"
    else:
        reply = f"You said: {msg.text}"
    channel.send(OutboundMessage(to=msg.sender, text=reply))
