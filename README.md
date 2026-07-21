# Clinic WhatsApp Assistant

A WhatsApp assistant for small clinics: patients book/reschedule visits, ask
timings/services, get medicine & appointment reminders, and receive report
files — staff run it all from a simple web dashboard. Built behind a
provider-agnostic `MessagingChannel` adapter so migrating from Twilio to the
Meta Cloud API later is a config swap, not a rewrite.

**Deliberately boring stack:** FastAPI + SQLite + an in-process scheduler,
one uvicorn worker. No Docker, no Postgres, no Redis, no queues — at the
target scale (tens of clinics) there's nothing they'd buy except moving
parts. Every upgrade path is documented where it matters.

## What's here

```
app/
  config.py                 # settings from env (.env)
  db.py                     # engine/session + tenant_session() scoping
  log_setup.py              # ONE combined log: logs/bot.log (app + server)
  channels/
    base.py                 # MessagingChannel + message models  <-- the boundary
    twilio_channel.py       # Twilio impl: text, media, tappable list/buttons
    factory.py              # picks the adapter from CHANNEL_PROVIDER
  conversation/             # FSM state store (in-memory, 48h TTL)
  intent/                   # rules first; optional Gemini fallback (llm.py)
  handlers/
    router.py               # entry point: identity → state machine → dispatch
    identity.py             # first contact = patient + consent + audit
    menu.py                 # the tappable main menu (typed digits also work)
    booking.py              # slot pick → confirm → booked / reschedule / cancel
    clinic_info.py          # timings & services from the DB, never AI-generated
    reply.py                # Reply(text, options) — what handlers hand back
    source_token.py         # [ref:source-campaign] attribution parser
  models/ repositories/     # SQLAlchemy models; ALL queries live in repositories
  scheduling/               # slot generation + reminder engine (APScheduler)
  static/dashboard.html     # the staff dashboard (single file, no build step)
  internal_api.py           # staff JSON API under /internal (bearer token)
  main.py                   # FastAPI app: webhook, /dashboard, /media
alembic/                    # migrations (run on SQLite; Postgres-ready)
docs/                       # build sessions, master plan, architecture, runbook
scripts/                    # create_clinic.py, set_clinic_profile.py
logs/bot.log                # tail this while debugging (gitignored)
media/                      # report files staff send to patients (gitignored)
```

Two rules: nothing outside `channels/` imports Twilio, and nothing outside
`repositories/` writes queries.

## Setup

1. **Python 3.10+**, then:
   ```bash
   python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. **Twilio sandbox:** Console → Messaging → Try it out → activate the WhatsApp
   sandbox. From your phone, WhatsApp `join <your-keyword>` to `+1 415 523 8886`.
3. **Config:** `cp .env.example .env`, fill in the Twilio SID + token.
4. **Database & clinic:**
   ```bash
   alembic upgrade head    # creates ./clinic_bot.db (SQLite)
   python -m scripts.create_clinic --name "Mehra Eye Clinic" --whatsapp-number "+14155238886"
   python -m scripts.set_clinic_profile --whatsapp-number "+14155238886" --profile-json scripts/example_profile.json
   ```
   The profile is what menu items 2 (timings & address) and 3 (services)
   reply with — served verbatim, never AI-generated.

## Run it

```bash
uvicorn app.main:app --port 8001        # see docs/runbook.md for the full loop
ngrok http 8001                         # second terminal
```

Put the ngrok URL in `.env` → `PUBLIC_BASE_URL` (restart uvicorn) and in the
Twilio sandbox webhook (`…/webhook/twilio`, POST). Then message the sandbox
number: you'll be greeted with a **tappable menu** (list/buttons on WhatsApp;
typing 1–6 always works too).

- **Staff dashboard:** `http://localhost:8001/dashboard` — sign in with
  `INTERNAL_API_TOKEN` from `.env`. Patients, appointments, review queue,
  send messages / report files, manage medicine reminders.
- **One log to tail:** `logs/bot.log` — every inbound, route decision, send,
  reminder, and server line in plain text.

## AI in this bot (optional, off by default)

Set `GEMINI_API_KEY` in `.env` and free-text understanding upgrades: rules
still answer instantly when a keyword matches, and everything else (Hinglish,
Devanagari, phrasing the rules miss — "doctor ki timing kya hai") goes to
Gemini Flash, which only picks one of the fixed intents. The LLM never writes
patient-facing text, never sees clinic facts, and any failure just falls back
to the normal menu. No key = the old rules-only behavior.

## Test

```bash
pytest        # SQLite in-memory; no services, no network
```

## Sandbox limits to remember

Shared Twilio-branded number · session expires 3 days after each `join` ·
1 msg / 3 sec · staff free-form/report sends only deliver within 24h of the
patient's last message. These go away with a registered sender (and approved
templates for out-of-window notifications).
