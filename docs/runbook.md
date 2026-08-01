# Runbook

How to run this locally, day to day, plus the multi-clinic model and where
things live. This file is the one to keep updated as the setup changes —
treat it as the source of truth over memory/chat history.

**Current channel: `CHANNEL_PROVIDER=meta`** (WhatsApp Cloud API). Twilio
still exists as a fallback provider (`CHANNEL_PROVIDER=twilio`) but isn't
what's configured right now — see [Provider config](#provider-config-env) if
you need to switch back.

---

## 1. Running the app

One terminal for the app, one for the tunnel.

**App:**
```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```
- Add `--reload` while actively editing code.
- **`.env` changes are only read at process startup.** `--reload` reloads
  changed `.py` files but does **not** re-read `.env` — any `.env` edit
  (token, phone number id, feature flag) needs a full stop + restart.
- Port **8001** is this repo's convention (port 8000 may be taken by an
  unrelated project on this machine).

**Tunnel:**
```powershell
ngrok http 8001
```
Copy the `https://…ngrok-free.app` URL it prints, put it in `.env` as
`PUBLIC_BASE_URL` (no trailing slash), **restart the app**.

### ⚠️ The #1 way this breaks: two servers, wrong one restarted

If a server was already running before you start a new one, `uvicorn` on
port 8001 fails to bind and `--port 0`/autoPort-style tooling may silently
put the real one on a **different port**. ngrok always forwards to whatever
port it was told at *its own* startup — not necessarily 8001.

**Always confirm what ngrok is actually forwarding to before assuming a
restart worked:**
```powershell
curl http://127.0.0.1:4040/api/tunnels
```
Look at `tunnels[0].config.addr` — that's the real local port. Restart
*that* port's process, not just "the" uvicorn you happen to see in a
terminal. `Get-NetTCPConnection -LocalPort <port> -State Listen` tells you
the PID actually bound there; cross-check with
`(Get-CimInstance Win32_Process -Filter "ProcessId = <pid>").CommandLine`
before killing anything.

### Sanity checks

- Local: `http://127.0.0.1:<port>/health` → `{"status":"ok","channel":"meta"}`.
- Through the tunnel: `curl https://<ngrok-url>/health` (curl bypasses the
  browser warning below; a real browser does not).
- **ngrok free-tier browser warning** (`ERR_NGROK_6024` / "Visit Site"): a
  real browser hitting the public ngrok URL sees an interstitial page and
  must click through. This does **not** affect Meta's webhook POSTs or
  `curl` — only human browser visits. It reappears periodically per browser
  session; there is no config fix on the free tier (see
  `https://ngrok.com/docs/errors/err_ngrok_6024` — an authtoken does *not*
  remove it, only a paid plan does).
  **Practical fix: don't use the ngrok URL for your own dashboard use.**
  Reach the dashboard locally instead (see §3) — ngrok is only needed so
  Meta's servers can reach your webhook from the internet.

---

## 2. URLs

| What | URL |
|---|---|
| Dashboard (local, no warning page — use this day to day) | `http://127.0.0.1:<port>/dashboard` |
| Dashboard (public, via ngrok — click through the warning once) | `https://<ngrok-url>/dashboard` |
| Health check | `http://127.0.0.1:<port>/health` |
| Meta webhook (configure this in Meta App Dashboard → WhatsApp → Configuration) | `https://<ngrok-url>/webhook/meta` |
| Twilio webhook (only if `CHANNEL_PROVIDER=twilio`) | `https://<ngrok-url>/webhook/twilio` |
| Internal/staff API base (what the dashboard calls) | `http://127.0.0.1:<port>/internal/*` |
| Report/media files (unguessable names, fetched by WhatsApp) | `https://<ngrok-url>/media/<uuid>` |

`<port>` = whatever `curl http://127.0.0.1:4040/api/tunnels` says right now
— don't hardcode 8001, confirm it (see §1 warning above).

---

## 3. Staff dashboard & authentication

Open the dashboard, sign in with a **bearer token** (no username/password
accounts yet — see [Not implemented](codebase-overview.md)).

Two kinds of token:

- **Admin token** = `.env`'s `INTERNAL_API_TOKEN`. Logging in with it shows
  **every clinic** via a picker in the sidebar, plus an extra **"Clinics
  (admin)"** nav item for adding/removing clinics and issuing their tokens.
- **Clinic token** = a per-clinic `dashboard_token`. Logging in with one
  locks the whole session to **that one clinic only** — no picker, no
  "Clinics" nav item, and the server itself rejects (`403`) any request for
  another clinic's data even if someone tries to call the API directly. This
  is real tenant isolation, not just a hidden UI element.

Check current role from a token without logging in:
```
GET /internal/whoami   (Authorization: Bearer <token>)
→ {"role": "admin", "clinic_id": null}
→ {"role": "clinic", "clinic_id": "<uuid>"}
```

### Where the admin token lives
`.env` → `INTERNAL_API_TOKEN=`. If this is empty **and** no clinic has a
token set, the `/internal/*` API fails closed (`503`) — nobody can log in
until at least one is configured.

---

## 4. Adding / removing a clinic

**Two ways — pick whichever fits:**

### A. Dashboard (recommended — token is generated automatically)
1. Log in with the **admin** token.
2. Sidebar → **"Clinics (admin)"** → **"+ Add clinic"**.
3. Fill in name, WhatsApp number (strict E.164 — see warning below),
   timezone. Submit.
4. A dashboard token for that clinic is generated on the spot and shown
   **once** in a copy-able banner. Save it now — it is never shown again
   (only "Rotate token" from that same screen can issue a new one, which
   invalidates the old one immediately).
5. Hand that token to that clinic's staff. They log in with it and see only
   their own data.

**Remove** = the "Remove" button on the same screen. This is a **soft
delete**: the clinic's WhatsApp number stops being answered and its
reminders pause, but nothing is deleted — no patients, appointments, or
audit history are touched. "Restore" brings it right back. (A hard delete
isn't offered on purpose — it would either cascade-destroy real patient
history or leave orphaned rows, for no real benefit over deactivation.)

### B. CLI (scripting/automation, or no admin token handy)
```powershell
python -m scripts.create_clinic --name "<name>" --whatsapp-number "<E.164>"
python -m scripts.set_clinic_token --whatsapp-number "<E.164>"        # auto-generates + prints a token
python -m scripts.set_clinic_profile --whatsapp-number "<E.164>" --profile-json <path>.json
```
There is no CLI equivalent for deactivating a clinic today — use the
dashboard's "Remove" button for that.

### ⚠️ WhatsApp number MUST be exact E.164 — no spaces, no dashes
`+14155238886` — not `+1 415-523-8886`, not `+91 9955663344`. Inbound
tenant resolution is an **exact string match** against what Meta's webhook
sends, so a malformed number doesn't error anywhere — it just silently
never receives a reply, forever, with nothing in the logs to point at why.
The dashboard's "Add clinic" form validates this now (rejects bad input);
the CLI script currently does not, so double-check what you type there.

---

## 5. ⚠️ Multi-clinic model: what's actually multi-tenant vs. not

Be precise about this — the two halves of "multi-clinic" behave very
differently today:

**Dashboard / data / staff access — fully multi-tenant.**
Every clinic's patients, appointments, regimens, reception messages, and
audit trail are isolated by `clinic_id` (enforced at the query layer and,
on Postgres, by row-level security too). Clinic A's staff, logged in with
Clinic A's token, cannot see or touch Clinic B's data under any
circumstance — verified by the auth tests. Any number of clinics can exist
in the registry and be managed independently from the dashboard.

**WhatsApp send/receive — now per-clinic (each clinic can have its own number).**
As of 2026-07-24, each clinic can carry its OWN Meta credentials
(`clinics.meta_phone_number_id` + `clinics.meta_access_token`). At send time
`get_channel_for_clinic()` (`app/channels/factory.py`) picks that clinic's own
channel, so its replies, reminders, and staff sends go out **from its own
WhatsApp number**. A clinic with no credentials configured falls back to the
shared `.env` number (`META_PHONE_NUMBER_ID`) — so single-number setups behave
exactly as before, unchanged.


Set a clinic's own number in the dashboard: **Clinics (admin) → the clinic's
"WhatsApp…" button** → enter its Meta phone number ID + access token → Save
(or fill these in on the "+ Add clinic" form at onboarding). Clear the phone
number ID and save to revert a clinic to the shared number. The access token is
write-only: the API never returns it (only a `has_whatsapp_config` flag and the
non-secret `meta_phone_number_id`).

**Numbers on a SEPARATE Meta app are now supported too** (2026-07-24). A clinic
can carry its own `meta_app_secret` + `meta_verify_token` (dashboard: Clinics →
the clinic's "WhatsApp…" button, or the "+ Add clinic" form). Then:

- **Inbound signature**: the single `/webhook/meta` resolves which clinic a
  webhook is for (from the recipient number in the payload) and verifies the
  signature against **that clinic's own App Secret** if set, else the global
  one. A number on its own app must be signed by its own app's secret — the
  global secret is not accepted for it (and vice-versa). See
  `_verify_inbound_signature` in `app/main.py`.
- **GET handshake**: `/webhook/meta` (GET) accepts the global verify token OR
  any clinic's own `meta_verify_token`, so a separate app can complete its own
  subscription handshake.
- **Outbound**: sends from the clinic's own `meta_phone_number_id` with its own
  access token (else the shared token).

**What you still must do Meta-side for a separate-app clinic** (facts, not app
limits):

1. Set that clinic's **App Secret** in the dashboard (Meta App dashboard →
   Settings → Basic → App Secret). Without it, its inbound messages fail the
   signature check (403) and the bot won't reply.
2. In that Meta app, configure the WhatsApp **webhook**: callback URL
   `https://<ngrok>/webhook/meta`, verify token = the global one (or the
   clinic's own if you set one), and subscribe to the **messages** field.
3. Add your test phone to that app's **allowed recipients** (test numbers only
   message whitelisted numbers).
4. Use a **permanent System-User token**, not the ~24h temporary one.

One webhook URL still serves every app — you do NOT need multiple ngrok
tunnels. All numbers point at the same `/webhook/meta`; the app sorts out which
clinic (and which secret) each request belongs to by the number it was sent to.

**How multiple *staff/users* interact today, concretely:**
- One admin (holds `INTERNAL_API_TOKEN`) sees and manages every clinic from
  one login, including adding/removing clinics, issuing their tokens, and
  configuring each clinic's own WhatsApp number.
- Each clinic's own staff hold only their clinic's token and see only their
  own dashboard data; their patients message and get replies on **that
  clinic's own number** if configured, else the shared number. There's no
  per-staff-member login yet (no accounts, roles, or audit-by-user); everyone
  signed into a given token acts as that same shared identity (see
  `entered_by`, a free-text name field, not real auth).

**Clinic location / directions:** each clinic profile now carries an address
(free text, e.g. "Plot 27, behind City School") and a Google Maps link
(`clinic_profiles.maps_url`). When a patient asks for directions/location/
timings, the reply includes the address and a tappable "📍 Directions:" maps
link. Set both on the "+ Add clinic" form at onboarding, or later in
**Clinic info → Timings & address**.

---

## 6. Provider config (`.env`)

Current: `CHANNEL_PROVIDER=meta`.

| Var | What |
|---|---|
| `META_ACCESS_TOKEN` | Bearer token for the Graph API. **Temporary tokens from Meta's "API Setup" quick-start page expire roughly every 24h** — this has already caused "the bot stopped replying" twice in this project's history (Graph returns `401, code=190, "Authentication Error"` on send while `GET`s still succeed, which is confusing — always check `debug_token` on the Graph API to see the real expiry). **Fix for good: generate a permanent System-User token** (Meta Business Settings → System Users → generate a token scoped to `whatsapp_business_messaging` + `whatsapp_business_management`) instead of re-copying the temporary one. |
| `META_PHONE_NUMBER_ID` | The specific phone number's Graph node id — **not** the WABA (WhatsApp Business Account) id. Sending to the WABA id fails with `400, "does not support this operation"`. Confirm which is which via `GET /v21.0/<WABA_ID>/phone_numbers` — the WABA's `name` typically reads something generic like "Test WhatsApp Business Account"; the actual sendable node has a `display_phone_number`. |
| `META_VERIFY_TOKEN` | Your own arbitrary string; must match exactly what's typed into Meta's webhook config GET-verification step. |
| `META_APP_SECRET` | Signs inbound webhooks (`X-Hub-Signature-256`); keep `VALIDATE_META_SIGNATURE=true` in anything beyond quick local debugging. |
| `INTERNAL_API_TOKEN` | The **admin** dashboard token — see §3. |

To switch back to Twilio: `CHANNEL_PROVIDER=twilio` + the `TWILIO_*` vars,
webhook becomes `/webhook/twilio`, restart.

---

## 7. First-time / fresh-checkout setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
# fill in: CHANNEL_PROVIDER, META_* (or TWILIO_*), INTERNAL_API_TOKEN
.\.venv\Scripts\python.exe -m alembic upgrade head
python -m scripts.create_clinic --name "Your Clinic" --whatsapp-number "+14155238886"
python -m scripts.set_clinic_token --whatsapp-number "+14155238886"
python -m scripts.set_clinic_profile --whatsapp-number "+14155238886" --profile-json scripts/example_profile.json
```

---

## 8. The one log to tail

Everything — inbound messages, route decisions, sends, reminders, server
lines — lands in **`logs/bot.log`** (plain text, rotates at ~2 MB × 5).

```powershell
Get-Content logs\bot.log -Tail 30 -Wait
```

Healthy exchange:
```
... INFO  clinic-bot: Inbound wamid.xxx from +91xxxxxxxxxx
... INFO  app.handlers.router: +91xxxxxxxxxx @ Demo Clinic: main_menu -> booking_pick_slot
... INFO  app.channels.meta_channel: Sent interactive wamid.yyy (list×7) to +91xxxxxxxxxx
```
Broken send (expired/wrong token):
```
... ERROR app.channels.meta_channel: Graph send failed (401, code=190) to ...: Authentication Error
```
Message *bodies* never appear in logs — free text the bot couldn't answer
lands in the dashboard's Review queue instead.

---

## 9. Feature flags currently in effect (defaults, unset in `.env`)

| Flag | Default | Effect |
|---|---|---|
| `INTERACTIVE_BUTTONS` | `true` | Native WhatsApp list/button messages; `false` forces plain numbered text everywhere. |
| `SCHEDULER_ENABLED` | `true` | The in-process reminder poller runs (every `REMINDER_POLL_SECONDS`, default 60s). |
| `GEMINI_API_KEY` | empty | Empty = rules-only free-text intent matching. Set a key to add Gemini as a fallback classifier for text the rules miss. |
| `ADHERENCE_CHECKINS_ENABLED` | `true` | Medicine dose reminders carry ✅ Taken / Skipped buttons and track adherence. |

---

## 10. Media files

Staff-sent report files live in `media/` with random UUID names (fetched by
WhatsApp via the public ngrok URL). Gitignored, safe to empty periodically.
