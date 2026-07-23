# Architecture

> Living document (see master plan §5). Updated per session as the system
> grows. Current as of **Session 1** (persistence foundations).

## System overview

```
WhatsApp (patient)
   │
   ▼
Twilio / Meta  ──webhook──►  FastAPI (app/main.py)
                                │  channel adapter normalizes payloads
                                ▼
                        app/channels/*  ◄── the provider boundary
                                │  InboundMessage / OutboundMessage only
                                ▼
                        app/handlers/*  (router.py = entry: identity → FSM → menu dispatch)
                                │
                                ▼
                        app/repositories/*  (the only place queries live)
                                │
                                ▼
                        SQLite file DB (tenants, patients, consent, audit…)
                        + in-process conversation state & scheduler
```

> **Infra ADR (Session 9):** SQLite + in-memory state + APScheduler in ONE
> uvicorn worker is the *blessed* deployment, not a stopgap. Redis was
> removed entirely; Postgres remains a `DATABASE_URL` swap (the RLS
> migrations are dialect-gated and dormant on SQLite). Revisit only if the
> product genuinely needs multiple worker processes.

Two hard boundaries, both established early on purpose:

1. **Channel boundary** (`app/channels/base.py`): nothing outside
   `app/channels/` imports Twilio or Meta types. Swapping providers is a
   config + adapter change (proven in Session 14).
2. **Repository boundary** (`app/repositories/`): handlers never write
   inline SQL/ORM queries. Every repository function takes the `Session`
   first and requires an explicit `clinic_id` for tenant data.

## Data model (Session 1)

All ids are UUIDs generated **client-side** (`uuid4`) — the RLS pattern below
needs to know a new clinic's id *before* the first INSERT. `created_at`
columns are set by the database (`server_default=now()`).

| Table | Purpose | Notable columns / constraints |
|---|---|---|
| `clinics` | Tenant registry | `whatsapp_number` **unique** (one dedicated number per clinic — guardrail #7); `timezone` |
| `patients` | Patient per clinic | FK `clinic_id`; **unique (`clinic_id`, `phone_e164`)** — the same human at two clinics is two rows; first-touch `source`/`campaign` (written once, Session 2) |
| `consent_records` | Logged, timestamped consent (guardrail #2) | `consent_type` ∈ {`service`,`marketing`} (VARCHAR + CHECK, validated in Python too); active = `revoked_at IS NULL`; `raw_context` records what triggered the grant |
| `audit_log_entries` | **Append-only** DPDP audit trail | `event_type` (indexed), JSON `payload` (JSONB on Postgres); index (`clinic_id`,`created_at`) |
| `clinic_profiles` | Patient-visible clinic facts (Session 4) | PK = `clinic_id` (1:1 with clinic); `timings` JSON (per-weekday `[open, close]` ranges — split shifts supported), `address`, `services` JSON. Operator-entered via `scripts/set_clinic_profile.py`, served verbatim — **never AI-generated**. Under RLS (migration 0002) |
| `unmatched_messages` | Intent-miss review queue (Session 5) | Token-stripped free text the classifier couldn't route + provider message id. Deliberately NOT audit entries: raw patient text must be retention-managed/deletable (Session 15 sets the schedule); the audit log is immutable and body-free. Under RLS (migration 0003) |
| `appointments` | Bookings (Session 6) | `slot_start`/`slot_end` UTC (display in `Clinic.timezone`); status `booked`/`rescheduled`/`cancelled`/`completed` — reschedules update the row, one active appointment per patient (POC model). Slots computed from `clinic_profiles.timings` (`app/scheduling/slots.py`), no calendar sync yet (Phase 3). Under RLS (migration 0004) |
| `scheduled_reminders` | Generic future sends (Session 7) | kind `appointment`/`medicine`/`follow_up`/`broadcast`; JSON payload (`text` + kind facts); `ref_id` → the appointment/regimen/broadcast that caused it (cancelling that cancels these); status `pending`→`sent`/`failed`/`cancelled` (`failed` terminal in v1, no auto-retry). Under RLS (migration 0005) |
| `medicine_regimens` | Structured medicine entry (Session 8) | Receptionist-entered ONLY (OCR is v2); clinic-local `times` JSON expanded into reminder rows at entry, horizon-capped (30d default; top-up job is the Celery-upgrade TODO); `note` included verbatim in texts only if provided. Under RLS (migration 0006) |

**Audit `event_type` registry** — every session that introduces an event adds
it here (Session 15 reviews completeness):

| Event | Introduced | Emitted when |
|---|---|---|
| `patient_created` | Session 2 | First contact creates a patient (`app/handlers/identity.py`) |
| `consent_granted` | Session 2 | `service` consent recorded on first contact (`app/handlers/identity.py`) |
| `reception_handoff_requested` | Session 3 | Patient completed the "talk to reception" flow (`app/handlers/router.py`). Payload = message id only — bodies never enter the audit log |
| `appointment_booked` / `appointment_rescheduled` / `appointment_cancelled` | Session 6 | Every appointment transition (`app/handlers/booking.py`) |
| `reminder_scheduled` / `reminder_sent` / `reminder_failed` / `reminder_cancelled` / `reminder_skipped_no_consent` | Session 7 | Reminder lifecycle (`booking.py` hooks + `app/scheduling/engine.py`) |
| `regimen_created` / `regimen_ended` | Session 8 | Medicine regimen lifecycle (`app/internal_api.py`). Payload = ids/counts only — medicine names are clinical content and stay out of the audit log |

**Audit payload rule:** event *facts* only (ids, types, statuses). Never
clinical content, never message bodies containing health data, never secrets.

## Tenant isolation

Isolation is enforced **twice** — belt and braces:

**Layer 1 — code:** every repository query filters by `clinic_id` explicitly.
This is what SQLite unit tests exercise.

**Layer 2 — Postgres row-level security (RLS):** migration `0001` enables, on
every patient-data table (`patients`, `consent_records`, `audit_log_entries`):

```sql
ALTER TABLE <t> ENABLE ROW LEVEL SECURITY;
ALTER TABLE <t> FORCE ROW LEVEL SECURITY;   -- binds the table owner too
CREATE POLICY tenant_isolation ON <t>
  USING      (clinic_id = current_setting('app.current_clinic_id', true)::uuid)
  WITH CHECK (clinic_id = current_setting('app.current_clinic_id', true)::uuid);
```

### Tenant resolution (Session 2)

One dedicated WhatsApp number per clinic means the inbound `To` number *is*
the tenant key: adapters expose it as `InboundMessage.recipient` (E.164, no
prefix — Twilio maps `To`; the Meta adapter must map the receiving number,
Session 14). The identity handler looks it up via
`clinics.get_clinic_by_whatsapp_number()` and only then opens the
`tenant_session`. Unknown recipient → message dropped with an error log
(register the clinic with `python -m scripts.create_clinic`).

### The session-variable pattern

The active tenant is a Postgres session variable (GUC),
**`app.current_clinic_id`**, set per transaction:

```sql
SELECT set_config('app.current_clinic_id', '<clinic uuid>', true);
--                                                          ^^^^ is_local:
--                        variable evaporates at COMMIT/ROLLBACK
```

Because `is_local=true` makes the setting *transaction-scoped*, it must be
re-applied on every new transaction. `app/db.py` does this with a SQLAlchemy
`after_begin` session listener:

```python
with tenant_session(clinic.id) as session:   # app/db.py
    # every transaction this session opens re-sets the GUC first;
    # all repository calls inside are tenant-scoped at the DB level
    ...
```

Handlers do **all work for one inbound message / one job inside one
`tenant_session(clinic_id)`**. The webhook resolves the tenant first
(`clinics.get_clinic_by_whatsapp_number(...)` on the inbound `To` number),
then opens the tenant session.

### Why this fails closed

The policies use the two-argument `current_setting(name, missing_ok := true)`,
which returns `NULL` when the variable is unset. `clinic_id = NULL` is never
true, so **a session that forgot to set the tenant sees zero rows and can
write zero rows** — a bug degrades to "nothing", not "everything".

### Deliberate exception: `clinics`

The `clinics` table is the tenant *registry*, not tenant data: it holds no
patient information, and the webhook must read it **before** any tenant
context exists (to answer "which clinic owns this inbound number?"). RLS on
it would be a chicken-and-egg block, so it is intentionally outside RLS.
Every table that touches a patient is inside.

### Caveats (deployment requirements, not code)

- **Superusers and roles with `BYPASSRLS` skip RLS entirely.** The app's DB
  role must be an ordinary role. `FORCE ROW LEVEL SECURITY` is set so even
  the table *owner* is bound (dev convenience ≠ escape hatch).
- Production hardening (Session 15 checks this): app role gets only
  `INSERT/SELECT` on `audit_log_entries` — no `UPDATE/DELETE` grants — making
  append-only a database guarantee, not just an application one.

### How it's tested

- SQLite unit tests (`tests/test_persistence.py`) cover migrations,
  round-trips, and repository-layer scoping. SQLite has no RLS, so those
  tests prove Layer 1.
- `TestPostgresRLS` proves Layer 2 with **unfiltered** queries: set
  `TEST_POSTGRES_URL` to a **throwaway** Postgres DB and run pytest —
  e.g. `TEST_POSTGRES_URL=postgresql+psycopg://clinic:clinic@localhost:5432/clinic_bot`
  against the docker-compose DB. Skipped when unset.

## Conversation state (Session 3)

WhatsApp is stateless per message; multi-step flows keep an explicit FSM
state per (clinic, phone) in a `ConversationStore` (`app/conversation/`):
`{"state": "main_menu", "context": {...}}`, TTL `CONVERSATION_TTL_HOURS`
(default 48h, refreshed on every message). Expired/absent state simply
re-greets with the menu — state is navigation position, never patient data;
everything that matters lives in the database.

One backend since Session 9: `InMemoryConversationStore` (process-local
dict, TTL semantics). Redis was removed on purpose — single-worker target,
and losing navigation state on a restart only re-shows the menu. A
multi-worker future reintroduces a shared store behind the same interface.

States so far: `main_menu` (digits 1–6 dispatch; `help` re-shows the menu;
unmatched → fallback text, which is where Session 5's intent classifier
plugs in), `awaiting_reception_message` (two-step reception handoff), and
the Session-6 booking flow, which opens on a `booking_menu` (New /
Reschedule / Cancel) and always picks a day before a slot list so a list
never mixes days: `booking_pick_day` → `booking_pick_date` (the "choose
another date" branch) → `booking_pick_slot` (paged 8-at-a-time under the
10-row WhatsApp cap) → `booking_confirm` (availability re-checked at
confirm — losing the race re-offers fresh slots for the same day).
Reschedule/cancel with several upcoming go through `booking_pick_appt`;
cancelling needs an explicit `booking_cancel_confirm`; and `booking_offer_new`
routes a dead-end (nothing to reschedule/cancel, or a just-cancelled slot)
back into booking. Reschedule UPDATES the one appointment row and swaps its
reminder; cancel marks it cancelled and kills the reminder. Unknown state
values self-heal to the menu, so old states can't strand a patient after a
deploy.

## Free-text intent (Session 5)

The router's fallback branch consults an `IntentClassifier`
(`app/intent/`) — the same seam pattern as the channel adapter. v1 is
`RuleBasedClassifier`: prioritized keyword/regex tables, checked
most-action-specific first (RECEPTION → BOOKING → TIMINGS → SERVICES →
THANKS → GREETING, with GREETING matching whole-message greetings only, so
"hi, what are your timings?" routes to timings).

**Session 9 — the promised v2, kept on a tight leash:** when
`GEMINI_API_KEY` is set, a `HybridClassifier` runs the rules first (free,
instant, deterministic) and sends only rule *misses* to Gemini Flash
(`app/intent/llm.py`). The model's entire authority is picking ONE label
from the closed Intent enum via structured output — it never writes
patient-facing text, never sees or generates clinic facts, and any
error/timeout (4s cap) degrades to the normal unmatched flow. Without a
key, behavior is exactly the rules-only v1. The guardrails stand: replies
the patient sees are always operator-entered content.

TIMINGS/SERVICES intents reuse the exact menu-item-2/3 read path
(`router._profile_reply`); BOOKING starts the Session-6 flow; RECEPTION
enters the same two-step handoff as menu item 6. Misses are written to
`unmatched_messages` — the review queue (now visible in the dashboard) that
tunes the rules and the LLM prompt. Since Session 9 a classifiable question
in the very first message is answered above the greeting menu instead of
being ignored.

## Interactive messages (Session 9)

Outbound messages can carry `Option`s (id, title, description). The Twilio
adapter renders them natively via the Content API: 2–3 options → WhatsApp
quick-reply buttons, 4–10 → a list message. Templates are generic per
*shape* (`clinicbot_list_6_desc_v1` …) with body/titles/ids filled from
content variables at send time, created lazily and reused (friendly_name
lookup → in-memory cache). Option ids are always the menu digits, and a tap
comes back as `ButtonPayload`/`ListId` → `InboundMessage.interactive_id` →
routed through the *same* code path as a typed digit. Any interactive-path
failure falls back to `OutboundMessage.as_plain_text()` (the numbered text),
so `INTERACTIVE_BUTTONS=false`, sandbox quirks, or Content API outages cost
nothing but polish.

## Reminder engine (Session 7)

`scheduled_reminders` + `app/scheduling/engine.py::send_due_reminders()`:
finds due `pending` rows, re-checks active `service` consent **at send
time** (STOP relies on this), sends via the channel adapter, flips status
with a per-reminder commit. Idempotent by status — only `pending` rows are
ever processed. RLS-respecting: the worker iterates the clinic registry and
opens a `tenant_session` per clinic, so it never needs a BYPASSRLS role.

**ADR — APScheduler in-process, not Celery+Redis:** the POC is one uvicorn
worker on a machine without Redis/Docker. APScheduler (started in the
FastAPI lifespan, `max_instances=1`, `coalesce=True`) is zero-infra, and
`send_due_reminders()` is a plain callable — the Celery upgrade (needed at
multiple workers / many clinics) reuses it as the task body unchanged.

Producers so far: appointment confirmation schedules a reminder
`APPOINTMENT_REMINDER_LEAD_HOURS` (24h) before the slot; reschedule swaps
it; cancel kills it. Sessions 8/11/12 add medicine, follow-up, broadcast.

Sandbox caveat: business-initiated sends outside the 24h service window
need approved templates on a registered sender — during POC testing,
reminders deliver reliably when the patient has messaged within 24h.

## Internal staff API (Session 8+)

`/internal/*` (`app/internal_api.py`) is the receptionist/operator surface —
patients never touch it. POC auth: one shared bearer token
(`INTERNAL_API_TOKEN`, constant-time compared; unset = 503 fail-closed).
Per-user staff auth arrives with the Phase-3 dashboard. Endpoints:
`POST /internal/regimens` (create + expand reminders; `dose` optional since
Session 9b; requires active service consent → 409 otherwise),
`POST /internal/regimens/{id}/end` (stop future sends), the dashboard reads
(`/clinics`, `/overview`, `/patients[/{id}]`, `/appointments`, `/unmatched`),
sends (`POST /messages` free text), patient-history writes (`PATCH
/patients/{id}` basic info, `POST /patients/{id}/prescriptions` and
`/follow-ups`, `GET|POST /instruction-hints`), and `POST /reports`.
Every send re-checks service consent; audit entries carry ids/lengths only,
never bodies or uploaded filenames. The dashboard itself is one static page
(`app/static/dashboard.html`) served at `/dashboard`; all data flows
through the token-authed API.

**Report delivery is a DOORBELL, not delivery (Session 9b correction).**
`POST /reports` now only sends a "your report is ready" notification —
never the file or a link — per master-plan guardrail #1 (no clinical result
in the WhatsApp body; India DPDP + WhatsApp health-data policy). An optional
uploaded file is stored privately under `media/` for the clinic's record and
a future authenticated portal; it is never surfaced in chat. (The earlier
Session-9 build sent the file as media — that was the guardrail miss this
corrects.)

## Medicine adherence check-ins (Session 9b)

After a medicine dose reminder is delivered, `app/scheduling/adherence.py`
opens an `adherence_checkins` row and schedules ONE follow-up
(kind=`follow_up`, ~45 min later, carrying `adherence_checkin_id`) asking
"did you take your medicine?". The engine's `_after_send` hook drives this;
`expire_stale` (run each poll) flips sent-but-unanswered check-ins to
`no_response` past the reply window. A patient confirmation ("OK/haan/liya"…)
is caught in the router — only outside multi-step flows, so a booking "yes"
is never hijacked — and marks the check-in `confirmed`. Two payoffs, both
deliberate: adherence data per dose, AND the reply re-opens the free 24h
WhatsApp service window so the next clinic message lands cheap (master plan
§8). The whole thing rides the Session-7 reminder engine, so consent gating
and cancel-on-regimen-end apply for free.

Dashboard patient-history records (`prescriptions`, `follow_ups`) are
clinic-side only — structured manual entry, optional attachments, no OCR,
nothing auto-sent to the patient.

## Append-only audit log

Three layers, weakest to strongest:

1. `app/repositories/audit.py` exposes `log_event()` and reads — no
   update/delete functions exist to call.
2. ORM mapper events on `AuditLogEntry` raise `RuntimeError` on any
   update/delete flush (`app/models/audit.py`).
3. Production Postgres grants: app role gets `INSERT`/`SELECT` only
   (see caveats above; deployment concern, verified in Session 15).

## Local development

```bash
pip install -r requirements.txt
alembic upgrade head          # creates ./clinic_bot.db (SQLite)
pytest                        # unit tests run on SQLite, no services needed
uvicorn app.main:app --reload --port 8001
```

No services to start — see docs/runbook.md for the full Twilio/ngrok loop.

Migration URL resolution (`alembic/env.py`): programmatic override on the
Alembic `Config` (tests) → else `DATABASE_URL` env / `.env` via app settings.

## Decisions (mini-ADRs)

| Decision | Why | Revisit when |
|---|---|---|
| **Sync SQLAlchemy** (not async engine) | Handler DB work is small per message; Celery workers (Session 7) are sync anyway; halves the plumbing complexity | Webhook latency shows DB waits dominating |
| **SQLite for unit tests, Postgres-gated RLS tests** | Tests run anywhere with zero services (this machine has no Docker); the migration chain is dialect-aware, and RLS assertions run against real Postgres via `TEST_POSTGRES_URL` | CI gets a Postgres service — then RLS tests run on every push |
| **Portable enum (`VARCHAR + CHECK`) for `consent_type`** | Native PG enums make adding a value an `ALTER TYPE` migration; CHECK keeps SQLite parity | Never, realistically |
| **Client-side UUID generation** | Tenant id must be known before the INSERT to set the RLS variable; also simplifies cross-table writes in one flush | — |
| **In-memory conversation store only (Redis removed, Session 9)** | Target scale is tens of clinics on one worker; a lost state = menu re-shown, never data loss. One less service to install/run/debug | Multi-worker deployment: bring back a shared store behind the same interface |
| **SQLite as the blessed DB (Session 9)** | Zero setup on the clinic-side deployment; volumes are tiny; Postgres stays a `DATABASE_URL` swap with the RLS migrations dormant until then | Multiple workers, or a managed multi-clinic SaaS deployment |
| **Interactive menus via generic per-shape Content templates (Session 9)** | A handful of variable-filled templates serve every message forever (no per-message template litter); option ids = menu digits so taps and typed numbers share one code path; plain-text fallback on any failure | Meta Cloud adapter (Session 14) sends native interactive objects directly |
| **Gemini = label-picker only, rules first (Session 9)** | Rules stay free/deterministic for the common 80%; the LLM only maps missed free text onto the closed Intent enum — no generated patient-facing text, no clinic facts, hard timeout, silent degrade | Review-queue data justifying more intents, or an on-prem/multilingual model swap |
| **Unmatched text in its own table, not the audit log** | Raw patient text may mention health matters → must be deletable under a retention schedule; the audit log is immutable and never holds bodies | Session 15 sets the retention schedule |
| **First message: greet + menu, but answer TIMINGS/SERVICES questions above it (revised Session 9)** | The old "greet only" behavior ignored a question asked in the first message ("doctor ki timing kya hai" got a bare menu); now the classifier runs and safe read-only intents are answered inline, then the menu follows | If review data shows first-message BOOKING/RECEPTION asks, route those too |
