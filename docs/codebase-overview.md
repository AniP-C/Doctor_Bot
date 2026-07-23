# Codebase Overview

This document explains what the current codebase does, how the main flows work,
which technologies are used, and where each responsibility lives. It is written
as a practical handover/reference for someone who needs to run, debug, or extend
the bot.

## 1. What This App Is

This is a multi-tenant WhatsApp assistant for clinics.

Patients message a clinic's WhatsApp number. The app identifies which clinic
owns that number, creates or loads the patient record, records service consent
on first contact, shows a menu, routes replies through a state machine, and can
handle clinic info, appointment booking/rescheduling, reception handoff, and
scheduled reminders.

The current implementation is a Twilio WhatsApp Sandbox POC, but the business
logic is intentionally provider-agnostic. Twilio details are isolated in
`app/channels/twilio_channel.py`; handlers only depend on the neutral
`MessagingChannel`, `InboundMessage`, and `OutboundMessage` interface.

Implemented sessions/features:

- Twilio webhook and channel adapter.
- Clinic, patient, consent, audit persistence.
- Tenant resolution by inbound WhatsApp number.
- Source tracking with `[ref:source-campaign]` tokens.
- In-memory conversation state machine (Redis removed in the 2026-07-21
  improvement pass; single-worker deployment is the blessed setup).
- Tappable patient menu (WhatsApp list/button messages with digit ids;
  typed numbers work identically; plain-text fallback on any failure).
- Clinic timings/address/services from DB-backed clinic profiles.
- Free-text intent: rules first, optional Gemini label-picker fallback
  behind `GEMINI_API_KEY` (closed intent set only, never generated replies).
- Appointment booking, rescheduling, cancellation (incl. BOOKING intent
  from free text).
- Generic scheduled reminder engine + appointment reminders.
- Structured medicine regimens entered by staff through an internal API.
- Staff dashboard at `/dashboard` (patients, appointments, review queue,
  send message / report file, manage regimens) over `/internal` JSON.
- Report file delivery: upload → `media/` (UUID names) → WhatsApp media
  send via `PUBLIC_BASE_URL/media/…`.
- One combined log at `logs/bot.log`.

Also added (2026-07-23 dashboard/patient-flow pass):

- Multi-clinic dashboard isolation: admin token (shared INTERNAL_API_TOKEN) sees
  all clinics; per-clinic `dashboard_token` scopes the dashboard to one clinic
  (no picker). Set with `scripts/set_clinic_token.py`.
- Manual patient add from the dashboard (`POST /internal/patients`, no consent —
  the patient must message the clinic before any send is allowed).
- One-tap medicine adherence: dose reminders carry ✅ Taken / Skipped buttons;
  the tap records adherence for that dose (no separate check-in message).
- Patient menu item 4 now lists the patient's active medicines.
- Reception inbox: "Talk to reception" messages are stored and shown on a
  dashboard Reception tab (reply + mark handled).
- Mark-visited: `POST /internal/appointments/{id}/complete` drops an appointment
  from the upcoming schedule.

Not implemented yet:

- Report-ready notification flow on the patient side (menu item 5 stub).
- Review flow.
- Broadcast campaigns.
- Multilingual menu layer.
- Full STOP/opt-out hardening pass.
- Per-user staff auth with accounts/roles (tokens are per-clinic/admin, not
  per-user).
- Any LLM/AI clinical flow (by design — AI only picks intent labels).

## 2. Tech Stack

Runtime:

- Python 3.10+
- FastAPI for HTTP routes and webhook handling.
- Uvicorn for local/dev serving.
- Twilio Python SDK for WhatsApp messaging in the POC.
- SQLAlchemy ORM for persistence.
- Alembic for migrations.
- SQLite file DB for dev AND the blessed small-scale deployment
  (Postgres remains a `DATABASE_URL` swap; RLS migrations are dialect-gated).
- In-memory conversation store (the only one — Redis removed).
- APScheduler for the reminder poller.
- httpx for Twilio Content API + Gemini calls.
- Pydantic Settings for environment configuration.
- Pytest for tests.

Local infrastructure: none — no Docker, no services.

Key dependency file:

- `requirements.txt`

## 3. Repository Map

Important top-level files:

- `app/main.py` - FastAPI app, Twilio webhook, health check, scheduler lifespan.
- `app/config.py` - environment-backed settings.
- `app/db.py` - SQLAlchemy engine/session factory and tenant-scoped sessions.
- `alembic/` - migration chain for all DB tables.
- `scripts/create_clinic.py` - operator CLI to register a clinic tenant.
- `scripts/set_clinic_profile.py` - operator CLI to seed/edit timings, address, services.
- `tests/` - unit tests for channels, routing, persistence, reminders, booking, medicine.
- `docs/architecture.md` - deeper architecture and RLS notes.
- `docs/clinic-whatsapp-bot-plan.md` - product/roadmap plan.
- `docs/BUILD_SESSIONS.md` - session-by-session build plan.

Application packages:

- `app/channels/` - provider adapter boundary.
- `app/conversation/` - FSM state store.
- `app/handlers/` - patient-facing business logic and routing.
- `app/intent/` - free-text intent classifier seam.
- `app/models/` - SQLAlchemy models.
- `app/repositories/` - all DB query/write helpers.
- `app/scheduling/` - slot generation, reminder worker, medicine reminder expansion.

## 4. Core Architecture

The high-level runtime path is:

```text
Patient WhatsApp
  -> Twilio webhook
  -> FastAPI /webhook/twilio
  -> TwilioChannel parses raw form payload into InboundMessage
  -> Router resolves clinic by inbound "To" number
  -> tenant_session(clinic_id)
  -> patient identity and consent
  -> conversation state machine
  -> handler writes DB changes and computes reply
  -> transaction commits
  -> state is saved
  -> channel sends OutboundMessage
```

Two boundaries are important:

1. Channel boundary:
   Only `app/channels/` knows about Twilio. Everything else uses
   provider-neutral message objects and the `MessagingChannel` interface.

2. Repository boundary:
   Handlers do not write inline SQL/ORM queries. Query logic lives in
   `app/repositories/`, and tenant data queries always include `clinic_id`.

## 5. Configuration

Settings live in `app/config.py` and load from environment variables or `.env`.

Important variables:

- `CHANNEL_PROVIDER`
  Current value is `twilio`. Future value can be `meta` after a Meta adapter is
  added.

- `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`
  Twilio credentials and sender number.

- `VALIDATE_TWILIO_SIGNATURE`
  Enables webhook signature validation.

- `PUBLIC_BASE_URL`
  Public HTTPS base URL used for Twilio signature validation AND for serving
  report files (`/media/…`) to WhatsApp — usually the ngrok URL locally.

- `INTERACTIVE_BUTTONS`
  `true` (default) sends tappable WhatsApp list/button menus; `false` forces
  the plain numbered-text rendering everywhere.

- `DATABASE_URL`
  SQLAlchemy DB URL. Defaults to `sqlite:///./clinic_bot.db` — the blessed
  setup. Conversation state is in-process (no setting; Redis was removed).

- `GEMINI_API_KEY`, `GEMINI_MODEL`, `INTENT_LLM_TIMEOUT_SECONDS`
  Optional Gemini fallback for free-text intent. Empty key = rules only.

- `SCHEDULER_ENABLED`
  Starts the APScheduler reminder poller from FastAPI lifespan when enabled.

- `REMINDER_POLL_SECONDS`
  Reminder poll interval.

- `APPOINTMENT_REMINDER_LEAD_HOURS`
  How far before an appointment reminder is scheduled.

- `INTERNAL_API_TOKEN`
  Shared bearer token for `/internal/*` endpoints. If empty, internal API
  endpoints fail closed with 503.

- `MEDICINE_REMINDER_HORIZON_DAYS`
  Number of days of medicine reminders pre-generated for open-ended/long
  regimens.

## 6. Webhook Flow

Entry point:

- `POST /webhook/twilio` in `app/main.py`

Steps:

1. `get_channel()` builds the configured channel adapter.
2. The Twilio form body is read into a plain dict.
3. If enabled, the Twilio signature is verified using the exact public URL.
4. The adapter converts Twilio payload fields into `InboundMessage`.
5. The inbound message id and sender are logged. The message body is not logged.
6. `handle_message(channel, inbound)` runs the business logic.
7. The route returns an empty TwiML `<Response></Response>` because replies are
   sent using the channel REST API.

Current channel behavior:

- Twilio addresses look like `whatsapp:+E164`.
- `TwilioChannel.parse_inbound()` strips `whatsapp:` so the app sees plain
  E.164 numbers.
- `TwilioChannel.send()` adds the prefix back before sending.
- `InboundMessage.recipient` is the clinic-side number the patient messaged.
  This is how the app resolves the tenant.

## 7. Tenant Resolution and Isolation

Each clinic has one dedicated WhatsApp number.

The inbound message's recipient number maps to a row in `clinics`:

```text
InboundMessage.recipient -> clinics.whatsapp_number -> Clinic.id
```

If no clinic is configured for that number, the message is dropped and an error
is logged. The patient is not sent a reply because the app does not know which
tenant context to use.

Tenant isolation has two layers:

1. Code-level scoping:
   Repository functions filter by `clinic_id`.

2. Postgres row-level security:
   Migrations enable RLS on tenant/patient-data tables. Policies compare each
   row's `clinic_id` to the Postgres session variable
   `app.current_clinic_id`.

`app/db.py` provides:

- `get_engine()`
- `get_session_factory()`
- `bind_tenant(session, clinic_id)`
- `tenant_session(clinic_id)`

`tenant_session()` installs a SQLAlchemy `after_begin` listener that sets the
tenant GUC at the start of every transaction. This matters because the setting
is transaction-scoped and disappears after commit/rollback.

The `clinics` table is intentionally not under RLS. It is the tenant registry
and must be readable before tenant context exists.

## 8. Patient Identity and Consent

Identity handler:

- `app/handlers/identity.py`

For every inbound message, the router calls `ensure_patient()` inside a
tenant-scoped session.

First contact:

- Creates a `Patient` row scoped to the clinic and phone number.
- Stores first-touch `source` and `campaign` from the source token, if present.
- Writes `patient_created` to the audit log.
- Records a `service` consent record.
- Writes `consent_granted` to the audit log.

Returning contact:

- Loads the existing patient by `(clinic_id, phone_e164)`.
- Does not create duplicate consent.
- Does not overwrite first-touch attribution.

Important guardrail:

- Consent is committed before the outbound reply is sent.

## 9. Source Tracking

Source token parser:

- `app/handlers/source_token.py`

Supported token format:

```text
[ref:source-campaign]
```

Examples:

- `[ref:qr-reception]` -> `source=qr`, `campaign=reception`
- `[ref:web-booking]` -> `source=web`, `campaign=booking`
- `[ref:qr]` -> `source=qr`, `campaign=None`

Rules:

- Only a token at the end of the message is parsed.
- The token is stripped before routing, display, unmatched logging, or echoes.
- The raw first message is still kept in `ConsentRecord.raw_context` as consent
  evidence.
- Invalid/absent tokens are treated as absent, not as user-facing errors.

## 10. Conversation State Machine

Conversation package:

- `app/conversation/store.py`

WhatsApp messages are stateless, so multi-step flows use an explicit FSM state:

```json
{"state": "main_menu", "context": {}}
```

The key is:

```text
conv:{clinic_id}:{phone_e164}
```

Backends:

- `RedisConversationStore`
  Production/default. Safe across workers.

- `InMemoryConversationStore`
  Tests and single-process dev. Not safe for multi-worker deployments.

State has a TTL controlled by `CONVERSATION_TTL_HOURS`, default 48 hours.

State is deliberately treated as navigation state, not patient data. Losing it
only causes the patient to be shown the menu again. Durable facts live in the
database.

Current states:

- `main_menu`
- `awaiting_reception_message`
- `booking_menu` (New / Reschedule / Cancel submenu)
- `booking_pick_day`
- `booking_pick_date` ("choose another date" branch)
- `booking_pick_slot` (one day's slots, paged 8-at-a-time)
- `booking_confirm`
- `booking_pick_appt` (reschedule/cancel with several upcoming)
- `booking_cancel_confirm` (explicit yes/no before cancelling)
- `booking_offer_new` ("book a new one instead?")

Unknown/corrupt states self-heal by resetting the patient to the main menu.

## 11. Router and Menu Flow

Router:

- `app/handlers/router.py`

Menu:

- `app/handlers/menu.py`

The patient-facing menu is numbered plain text because the Twilio Sandbox does
not support the interactive list/button experience used by registered WhatsApp
senders.

Menu options:

1. Book / reschedule appointment
2. Clinic timings & address
3. Services offered
4. My medicine reminders
5. Report status
6. Talk to reception

Routing behavior:

- New patient or expired/missing state:
  Greet and show the main menu. The initial message text is not treated as a
  menu choice.

- `main_menu` state:
  Accepts digits, simple spelled-out numbers, `help`, and free text.

- Option `1`:
  Starts appointment flow.

- Option `2`:
  Reads clinic timings/address from `clinic_profiles`.

- Option `3`:
  Reads services from `clinic_profiles`.

- Options `4` and `5`:
  Currently stubbed.

- Option `6`:
  Prompts the patient to type a reception message and moves to
  `awaiting_reception_message`.

- `awaiting_reception_message`:
  Logs `reception_handoff_requested` with message id only, acknowledges, and
  returns to `main_menu`.

Message bodies are not stored in the audit log.

## 12. Clinic Profile and Static Q&A

Clinic profile model:

- `app/models/clinic_profile.py`

Repository:

- `app/repositories/clinic_profiles.py`

Formatter:

- `app/handlers/clinic_info.py`

Operator CLI:

- `scripts/set_clinic_profile.py`

The profile contains:

- `address`
- `timings`
- `services`

Example timings shape:

```json
{
  "mon": [["09:00", "13:00"], ["17:00", "20:00"]],
  "sun": []
}
```

Example services shape:

```json
[
  {"name": "General consultation", "description": "walk-in and by appointment"},
  {"name": "Diabetic retinopathy screening"}
]
```

Important rule:

- Patient-visible facts are operator-entered and served verbatim. They are not
  AI-generated or paraphrased. Formatting is the only transformation.

## 13. Free-Text Intent Fallback

Intent package:

- `app/intent/base.py`
- `app/intent/rules.py`
- `app/intent/__init__.py`

The router uses an `IntentClassifier` interface so a future implementation can
be swapped in without changing route logic.

Current implementation:

- `RuleBasedClassifier`

Supported intents:

- `RECEPTION`
- `TIMINGS`
- `SERVICES`
- `THANKS`
- `GREETING`

The regexes are checked in priority order so action-specific messages win over
generic greetings. For example, "hi, what are your timings?" routes to timings,
not greeting.

Unmatched text:

- Gets a fallback reply.
- Is stored in `unmatched_messages`.

`unmatched_messages` is separate from the audit log because it contains raw
patient text and must remain deletable under a future retention policy.

## 14. Appointment Booking Flow

Booking handler:

- `app/handlers/booking.py`

Slot generation:

- `app/scheduling/slots.py`

Appointment repository/model:

- `app/repositories/appointments.py`
- `app/models/appointment.py`

POC assumptions:

- Slots are generated from `clinic_profiles.timings`.
- Slot length is fixed at 30 minutes.
- The app shows the next 6 free slots over the next 7 days.
- There is no external calendar/EMR sync yet.
- One active upcoming appointment per patient is the POC model.

Booking flow:

```text
Patient chooses menu option 1
  -> app checks for existing upcoming appointment
  -> if none, generate available slots
  -> patient chooses slot number
  -> app asks for confirmation
  -> app re-checks availability
  -> creates appointment
  -> audit logs appointment_booked
  -> schedules appointment reminder if far enough in future
  -> returns to main_menu
```

Manage existing appointment flow:

```text
Patient chooses menu option 1
  -> app finds upcoming appointment
  -> patient can reschedule, cancel, or keep it
```

Reschedule:

- Reuses the same slot-pick and confirmation states.
- Updates the existing row.
- Audit logs `appointment_rescheduled`.
- Cancels old pending reminders for the appointment and schedules a new one.

Cancel:

- Sets status to `cancelled`.
- Audit logs `appointment_cancelled`.
- Cancels pending reminders for the appointment.

Race handling:

- Availability is re-checked at confirmation time. If another patient took the
  slot, the app shows fresh available slots.

Timezone handling:

- Appointment times are stored UTC.
- Patient display converts to `Clinic.timezone`.

## 15. Reminder Engine

Reminder model:

- `app/models/reminder.py`

Repository:

- `app/repositories/reminders.py`

Worker:

- `app/scheduling/engine.py`

Scheduler startup:

- `app/main.py` FastAPI lifespan starts APScheduler when
  `SCHEDULER_ENABLED=true`.

Reminder kinds:

- `appointment`
- `medicine`
- `follow_up`
- `broadcast`

Reminder statuses:

- `pending`
- `sent`
- `failed`
- `cancelled`

How the worker runs:

1. Lists all clinics from the registry.
2. Opens a `tenant_session()` for each clinic.
3. Finds due `pending` reminders.
4. Re-checks active `service` consent at send time.
5. Sends through `MessagingChannel`.
6. Marks reminder as `sent`, `failed`, or `cancelled`.
7. Writes an audit event.
8. Commits per reminder so a crash does not re-send the full batch.

Design notes:

- Idempotency comes from status: only `pending` rows are processed.
- `failed` is terminal in v1; there is no automatic retry.
- Workers respect RLS by iterating clinics and using tenant sessions, not by
  bypassing RLS.

## 16. Medicine Reminder Flow

Internal API:

- `app/internal_api.py`

Medicine scheduling:

- `app/scheduling/medicine.py`

Regimen model/repository:

- `app/models/regimen.py`
- `app/repositories/regimens.py`

Endpoint:

```text
POST /internal/regimens
```

Auth:

- Requires `Authorization: Bearer <INTERNAL_API_TOKEN>`.
- If `INTERNAL_API_TOKEN` is empty, the endpoint returns 503.

Create regimen request includes:

- clinic WhatsApp number
- patient phone
- medicine name
- dose
- one or more clinic-local `HH:MM` times
- start date
- optional end date
- optional note
- `entered_by`

Create behavior:

1. Resolve clinic by WhatsApp number.
2. Load patient by phone inside tenant session.
3. Require active service consent.
4. Create a `MedicineRegimen`.
5. Expand regimen times into concrete `ScheduledReminder` rows.
6. Audit log `regimen_created` with ids/counts only.

Endpoint:

```text
POST /internal/regimens/{regimen_id}/end
```

End behavior:

- Sets regimen end date to today's date in the clinic timezone.
- Cancels future pending reminders tied to that regimen.
- Audit logs `regimen_ended`.

Important guardrails:

- Medicine entry is structured staff entry only.
- No OCR/photo extraction is implemented.
- Medicine names are clinical content and are not put into audit payloads.
- The optional note is included in reminder texts only if staff entered it.

## 17. Data Model Summary

Tables:

- `clinics`
  Tenant registry. One row per clinic. Unique `whatsapp_number`.

- `patients`
  Patient within one clinic. Unique `(clinic_id, phone_e164)`.

- `consent_records`
  Timestamped consent grants and future revocations. Active means
  `revoked_at IS NULL`.

- `audit_log_entries`
  Append-only audit events. Payloads should contain facts only.

- `clinic_profiles`
  Timings, address, services. One row per clinic.

- `unmatched_messages`
  Raw free-text messages that the intent layer could not classify.

- `appointments`
  Appointment slots and statuses.

- `scheduled_reminders`
  Generic future outbound messages.

- `medicine_regimens`
  Structured staff-entered medicine schedules.

All patient/tenant tables except `clinics` have RLS in Postgres migrations.

## 18. Audit Events

Events currently emitted include:

- `patient_created`
- `consent_granted`
- `reception_handoff_requested`
- `appointment_booked`
- `appointment_rescheduled`
- `appointment_cancelled`
- `reminder_scheduled`
- `reminder_sent`
- `reminder_failed`
- `reminder_cancelled`
- `reminder_skipped_no_consent`
- `regimen_created`
- `regimen_ended`

Audit rules:

- No message bodies.
- No clinical content.
- No secrets.
- Prefer ids, statuses, kinds, counts, timestamps.

Append-only is enforced by:

- Repository API exposing no update/delete path.
- ORM events raising on update/delete of `AuditLogEntry`.
- Intended production DB grants of insert/select only.

## 19. Migrations

Migration chain:

- `0001` - clinics, patients, consent records, audit log, initial RLS.
- `0002` - clinic profiles.
- `0003` - unmatched messages.
- `0004` - appointments.
- `0005` - scheduled reminders.
- `0006` - medicine regimens.

Migration behavior:

- PostgreSQL gets RLS policies.
- SQLite skips RLS because SQLite does not support it.
- JSON columns use JSON on SQLite and JSONB on PostgreSQL.
- Enum-like fields use portable `VARCHAR + CHECK` constraints, not native
  PostgreSQL enums.

## 20. Local Setup and Run

Install dependencies:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Apply migrations:

```bash
alembic upgrade head
```

Create a clinic for the Twilio Sandbox number:

```bash
python -m scripts.create_clinic --name "Demo Clinic" --whatsapp-number "+14155238886"
```

Seed the clinic profile:

```bash
python -m scripts.set_clinic_profile --whatsapp-number "+14155238886" --profile-json scripts/example_profile.json
```

Run the app:

```bash
uvicorn app.main:app --reload --port 8000
```

Expose locally to Twilio:

```bash
ngrok http 8000
```

Then set:

- `.env` `PUBLIC_BASE_URL` to the ngrok HTTPS base URL.
- Twilio Sandbox inbound webhook to:

```text
https://<your-ngrok-host>/webhook/twilio
```

## 21. Tests

Run:

```bash
pytest
```

Test coverage areas:

- Twilio adapter parsing/signature/send boundary.
- Source token parsing.
- Patient identity and consent creation.
- Router and state machine behavior.
- Conversation store TTL semantics.
- Clinic profile formatting.
- Rule-based intent classifier.
- Appointment booking/reschedule/cancel flow.
- Reminder engine lifecycle.
- Medicine regimen expansion/end flow.
- Persistence and repository scoping.

Most tests run against SQLite. PostgreSQL RLS tests are gated behind
`TEST_POSTGRES_URL` and should be run against a throwaway Postgres database.

## 22. Extension Points

Add Meta Cloud API:

- Implement `app/channels/meta_channel.py`.
- Extend `app/channels/factory.py`.
- Ensure `InboundMessage.recipient` is populated with the receiving clinic
  number.
- Handlers should not need changes.

Add a stronger intent classifier:

- Implement another `IntentClassifier`.
- Wire it in `app/intent/__init__.py`.
- Keep health/clinical guardrails in mind; current chat-path behavior is
  deterministic by design.

Move reminders to Celery:

- Reuse `send_due_reminders()` as the task body.
- Disable APScheduler in web workers.
- Keep per-clinic tenant sessions and status-based idempotency.

Add patient-facing medicine menu:

- Menu option 4 is currently a stub.
- Use `medicine_regimens` and `scheduled_reminders` as the existing backend.

Add reports/prescriptions:

- Keep storage behind an interface.
- Do not put clinical report contents or diagnoses in WhatsApp message bodies.
- Use WhatsApp only as a doorbell to a secure authenticated surface.

## 23. Operational Notes and Guardrails

- Register a clinic before testing the webhook. Unknown inbound numbers are
  dropped.
- Do not log raw message bodies in normal logs.
- Do not put patient message bodies in audit payloads.
- Do not put medicine names, diagnoses, report contents, or clinical results
  in audit payloads.
- Run exactly ONE uvicorn worker: conversation state is in-process.
- Do not run the app as a Postgres superuser or a role with `BYPASSRLS`.
- Keep `VALIDATE_TWILIO_SIGNATURE=true` outside quick local debugging.
- Twilio Sandbox users must join the sandbox before messages can be exchanged.
- Business-initiated reminders outside WhatsApp's service window require
  approved templates on a real registered sender.

## 24. Mental Model

The codebase is built around a few simple invariants:

- The receiving WhatsApp number tells us the clinic.
- The clinic id scopes every durable patient-data operation.
- First contact creates patient identity and records service consent.
- Conversation state is disposable navigation, not source of truth.
- Database rows are the source of truth for patients, appointments, consents,
  reminders, and regimens.
- Handlers decide behavior; repositories own queries.
- Channel adapters translate provider-specific WhatsApp details.
- Audit logs record event facts, not patient text or clinical content.
- Future sends are reminder rows processed by a consent-gated worker.

