# Clinic WhatsApp Assistant — walking skeleton

The thinnest end-to-end slice: a WhatsApp message goes to Twilio, reaches this
server, and gets a reply. Built behind a provider-agnostic `MessagingChannel`
adapter so migrating to Meta Cloud API later is a config swap, not a rewrite.

## What's here

```
app/
  config.py                 # settings from env
  channels/
    base.py                 # MessagingChannel interface + InboundMessage/OutboundMessage  <-- the boundary
    twilio_channel.py       # Twilio implementation
    factory.py              # picks the adapter from CHANNEL_PROVIDER
  handlers/
    echo.py                 # slice-1 logic (echo) — replace with the menu router next
  main.py                   # FastAPI app + /webhook/twilio route
tests/
  test_twilio_channel.py    # tests the adapter's parsing boundary
```

The rule: nothing outside `channels/` imports Twilio. Handlers only touch
`MessagingChannel`, `InboundMessage`, `OutboundMessage`.

## Setup

1. **Python 3.10+**, then:
   ```bash
   python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. **Twilio sandbox:** Console → Messaging → Try it out → activate the WhatsApp
   sandbox. From your own phone, WhatsApp `join <your-keyword>` to
   `+1 415 523 8886` so you're a test user.
3. **Config:** `cp .env.example .env` and fill in your Account SID + Auth Token.
   Leave `TWILIO_WHATSAPP_FROM` as the sandbox number for now.

## Run it

```bash
uvicorn app.main:app --reload --port 8000
```

In another terminal, expose it over HTTPS:

```bash
ngrok http 8000
```

Copy the ngrok `https://…` URL into two places:
- `.env` → `PUBLIC_BASE_URL` (no trailing slash), then restart uvicorn.
- Twilio → Sandbox settings → **When a message comes in** →
  `https://<your-ngrok>.ngrok-free.app/webhook/twilio` (POST).

Now message the sandbox number from your phone. You should get `You said: …`
back. That's the loop working.

> Signature validation is ON by default and needs `PUBLIC_BASE_URL` set to the
> exact public URL. If you're just poking around and it's rejecting requests,
> set `VALIDATE_TWILIO_SIGNATURE=false` temporarily — but turn it back on.

## Test

```bash
pytest
```

## Next slice

Replace `handlers/echo.py` with: parse the `[ref:…]` source token from the
first message → look up returning patients by phone → reply with a numbered
menu (interactive lists need a registered sender; use numbered text in the
sandbox). Keep it all behind the `MessagingChannel` interface.

## Sandbox limits to remember

Shared Twilio-branded number · session expires 3 days after each `join`
(rejoin to keep testing) · 1 msg / 3 sec · no custom templates (use free-form
replies inside the 24h window). These all go away with a registered sender.
