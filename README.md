# Clinic WhatsApp Assistant — walking skeleton

The thinnest end-to-end slice: a WhatsApp message goes to Twilio, reaches this
server, and gets a reply. Built behind a provider-agnostic `MessagingChannel`
adapter so migrating to Meta Cloud API later is a config swap, not a rewrite.

## What's here

```
app/
  config.py                 # settings from env
  db.py                     # engine/session + tenant_session() RLS scoping
  channels/
    base.py                 # MessagingChannel interface + InboundMessage/OutboundMessage  <-- the boundary
    twilio_channel.py       # Twilio implementation
    factory.py              # picks the adapter from CHANNEL_PROVIDER
  conversation/             # FSM state store: Redis (prod) / in-memory (dev), 48h TTL
  intent/                   # IntentClassifier seam; v1 = rule-based, no LLM in chat path
  handlers/
    router.py               # entry point: identity → state machine → menu dispatch
    identity.py             # first contact = patient + consent + audit; returning = load
    menu.py                 # numbered main menu + canned strings
    clinic_info.py          # items 2/3: timings & services from the DB, never AI-generated
    source_token.py         # [ref:source-campaign] attribution parser
  models/                   # Clinic, Patient, ConsentRecord, AuditLogEntry
  repositories/             # the only place queries live (always clinic-scoped)
  main.py                   # FastAPI app + /webhook/twilio route
alembic/                    # migrations (0001 = tables + row-level security)
docs/                       # living docs: build sessions, master plan, architecture
scripts/
  create_clinic.py          # operator CLI: register a clinic (tenant)
  set_clinic_profile.py     # operator CLI: seed/edit timings, address, services
  example_profile.json      # profile shape to copy for a real clinic
tests/
  test_twilio_channel.py    # tests the adapter's parsing boundary
  test_persistence.py       # migrations, scoped round-trips, append-only audit, RLS
  test_identity.py          # Session 2 acceptance flows (FakeChannel, no network)
  test_source_token.py      # [ref:…] parser cases
  test_router.py            # Session 3: menu routing, two-step FSM flow, fallback
  test_conversation_store.py# state store contract (in-memory + fakeredis)
  test_intent.py            # Session 5: free-text routing + unmatched review queue
```

Two rules: nothing outside `channels/` imports Twilio (handlers only touch
`MessagingChannel`, `InboundMessage`, `OutboundMessage`), and nothing outside
`repositories/` writes queries.

## Database & migrations

```bash
docker compose up -d       # Postgres 16 + Redis 7 for local dev
alembic upgrade head       # apply migrations (uses DATABASE_URL, defaults to compose DB)
```

Tenant isolation is enforced in code (clinic-scoped repositories) **and** by
Postgres row-level security — the pattern is documented in
[docs/architecture.md](docs/architecture.md). Unit tests run on SQLite (no
services needed); set `TEST_POSTGRES_URL` to a throwaway Postgres DB to also
run the RLS enforcement tests.

Before pointing the webhook at the app, register your clinic (the inbound
`To` number is how a message finds its tenant — unmatched numbers are
dropped):

```bash
python -m scripts.create_clinic --name "Mehra Eye Clinic" --whatsapp-number "+14155238886"
python -m scripts.set_clinic_profile --whatsapp-number "+14155238886" --profile-json scripts/example_profile.json
```

The second command seeds/edits what menu items 2 (timings & address) and
3 (services) reply with — copy `example_profile.json` and put the clinic's
real details in. This content is served verbatim, never AI-generated.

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

## Conversation state

Multi-step flows keep their position in a `ConversationStore`
(`CONVERSATION_STORE=redis` for real deployments, `memory` for a
single-worker dev run without Redis). Losing state only re-shows the menu —
patient data always lives in the database.

## Next slice

Session 9 (see [docs/BUILD_SESSIONS.md](docs/BUILD_SESSIONS.md)):
prescription PDF delivery — storage behind an interface, internal upload
endpoint, WhatsApp media send with app-mediated (never public) file access.

## Sandbox limits to remember

Shared Twilio-branded number · session expires 3 days after each `join`
(rejoin to keep testing) · 1 msg / 3 sec · no custom templates (use free-form
replies inside the 24h window). These all go away with a registered sender.
