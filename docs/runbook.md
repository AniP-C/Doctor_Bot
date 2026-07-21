# Runbook

How to run this locally, day to day. (Deploy/incident procedures get added
here once there's a real deployment — POC only for now.)

## Running the app + Twilio sandbox locally

Two terminals, both from the repo root.

**Terminal 1 — the app:**
```bash
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8001
```
Add `--reload` while actively editing code. **Env vars are only read at
startup** — `--reload` does NOT pick up `.env` changes, so any edit to
`.env` needs a full stop/restart of this process.

Port 8000 may be occupied by an unrelated project on this machine
(`uvicorn main:app` from the global Python interpreter) — this repo runs on
**8001** to avoid clashing with it. Check with:
```powershell
Get-CimInstance Win32_Process | Where-Object CommandLine -like "*uvicorn*"
```

**Terminal 2 — the tunnel:**
```bash
ngrok http 8001
```
Copy the `https://…ngrok-free.app` forwarding URL it prints.

### Wiring the tunnel in (every time the ngrok URL changes — i.e. every restart on the free tier)

1. `.env` → set `PUBLIC_BASE_URL` to the new URL (no trailing slash) →
   restart Terminal 1.
2. Twilio Console → Messaging → Try it out → Sandbox Settings →
   "When a message comes in" → `<same URL>/webhook/twilio`, method POST →
   Save.

Skipping step 1 → 403 (signature mismatch, since validation checks against
the exact signed URL). Skipping/mistyping step 2 → 404 (wrong path) or the
sandbox silently not forwarding.

### Sanity checks

- `http://127.0.0.1:8001/health` → `{"status":"ok","channel":"twilio"}`.
- ngrok's free-tier browser-warning interstitial (`ERR_NGROK_6024` /
  "Visit Site") only affects manual browser hits and API testing tools —
  Twilio's real webhook POSTs are not affected. To manually curl through it,
  add header `ngrok-skip-browser-warning: true`.
- Your test phone must have joined the sandbox: WhatsApp `join <keyword>`
  to `+1 415 523 8886`. That join **lapses after 3 days** — rejoin if
  messages stop getting replies.

## First-time / fresh-checkout setup

```bash
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env   # then fill in TWILIO_ACCOUNT_SID/AUTH_TOKEN, INTERNAL_API_TOKEN
.\.venv\Scripts\alembic.exe upgrade head
python -m scripts.create_clinic --name "Your Clinic" --whatsapp-number "+14155238886"
python -m scripts.set_clinic_profile --whatsapp-number "+14155238886" --profile-json scripts/example_profile.json
```

## Adding a clinic (multi-tenant)

```bash
python -m scripts.create_clinic --name "<name>" --whatsapp-number "<E.164>"
python -m scripts.set_clinic_profile --whatsapp-number "<E.164>" --profile-json <path>.json
```
See [scripts/example_profile.json](../scripts/example_profile.json) for the shape.

## The one log to tail (Session 9)

Everything — inbound messages, route decisions, sends, reminders, server
lines — lands in **`logs/bot.log`** (plain text, rotates at ~2 MB × 5).

```powershell
Get-Content logs\bot.log -Tail 30 -Wait
```

A healthy exchange looks like:

```
... INFO  clinic-bot: Inbound SMxxxx from +91xxxxxxxxxx
... INFO  app.handlers.router: +91xxxxxxxxxx @ Demo Clinic: main_menu -> booking_pick_slot
... INFO  app.channels.twilio_channel: Sent interactive SMyyyy (list×7) to +91xxxxxxxxxx
```

Message *bodies* never appear in logs — free text the bot couldn't answer is
in the dashboard's Review queue instead.

## Staff dashboard (Session 9)

`http://127.0.0.1:8001/dashboard` — sign in with `INTERNAL_API_TOKEN` from
`.env`, pick the clinic. Overview counts, patient list/detail, appointments,
the unanswered-questions review queue, send a WhatsApp message, send a
report file (PDF/JPG/PNG ≤ 10 MB), and add/end medicine regimens.

Notes:
- **Report files need ngrok**: the file is served from
  `PUBLIC_BASE_URL/media/<random-name>` for WhatsApp to fetch, so sends fail
  with a clear error when `PUBLIC_BASE_URL` is unset/stale.
- **24-hour window**: staff messages/files only deliver within 24 h of the
  patient's last message (WhatsApp rule; approved templates lift it later).
- Files land in `media/` with random names; clean the folder periodically —
  it is gitignored and safe to empty.

## Tappable menus (Session 9)

Menus/slot lists/confirmations go out as native WhatsApp list & button
messages (typing the number still always works). First interactive send
creates a handful of reusable `clinicbot_*` templates in Twilio → Content
Template Builder; they're found again by name after restarts. If anything
about them misbehaves, set `INTERACTIVE_BUTTONS=false` in `.env` (restart) —
everything falls back to the old numbered text.

## Gemini free-text fallback (Session 9)

Add `GEMINI_API_KEY=<key>` to `.env` (restart) and rule-missed free text
("doctor ki timing kya hai", Devanagari, misspellings) gets classified by
Gemini into the same fixed menu intents. Without the key the bot is exactly
the old rules-only version. Gemini being down/slow just means the normal
"pick an option" fallback — check `logs/bot.log` for `Gemini intent:` lines
and failures.
