# Changelog

One line per completed build session (see docs/BUILD_SESSIONS.md §4 for the
detailed session log).

- **2026-07-21 — Session 9: simplification & staff surface (user-requested
  improvement pass).** Infra diet: Redis/Postgres/Docker gone — SQLite +
  in-memory state + one worker is the blessed setup. One combined log at
  `logs/bot.log` (app + server + scheduler, bodies never). Tappable WhatsApp
  list/button menus via generic per-shape Content API templates (typed
  digits still work; plain-text fallback on any failure; taps route through
  the same digit path). Intent v2: rules first, optional Gemini Flash
  label-picker behind `GEMINI_API_KEY` (closed enum only, 4s cap, silent
  degrade); new BOOKING intent; first-message questions answered above the
  greeting menu. Staff dashboard at `/dashboard` (patients, appointments,
  review queue, send message / report file, regimens) over new tenant-scoped
  `/internal` endpoints; report uploads served from `media/` with UUID names.
- **2026-07-13 — Session 8: medicine reminders (structured entry).**
  `medicine_regimens` + authenticated `/internal` staff API: receptionist
  posts medicine/dose/times; clinic-local schedules expand into the
  Session-7 engine (30-day horizon cap); ending a regimen cancels all
  future sends; notes verbatim-only, medicine names kept out of audit.
- **2026-07-13 — Session 7: reminder & scheduling engine.** Generic
  `scheduled_reminders` engine (migration 0005) polled by in-process
  APScheduler (ADR: no Redis on dev; Celery-ready function). Consent
  re-checked at send time; idempotent by status; appointment confirmations
  now schedule a 24h-before reminder, reschedules swap it, cancels kill it.
- **2026-07-13 — Session 6: appointment booking & reschedule.** Slots
  generated from the clinic's hours (30-min, split-shift aware, UTC-stored,
  clinic-tz display); numbered pick → confirm → booked with audit trail;
  reschedule/cancel of the existing appointment; confirm-time availability
  re-check handles races; migration 0004.
- **2026-07-13 — Session 5: free-text intent fallback (rule-based v1).**
  `IntentClassifier` seam + `RuleBasedClassifier` (prioritized keyword
  regexes, zero LLM): free-text timings/address/services questions answer
  from the Session-4 data, "reception"/"talk to a person" enters the
  handoff flow, greetings/thanks get polite replies; unmatched text lands
  in the RLS'd `unmatched_messages` review queue (migration 0003).
- **2026-07-13 — Session 4: clinic profile & static Q&A.** `clinic_profiles`
  table (RLS'd, migration 0002); menu items 2 & 3 answer from the DB with
  grouped timings (split-shift aware, 12h clock), address, and bulleted
  services — operator-entered via `scripts/set_clinic_profile.py`
  (validated, partial edits, patient-visible preview), never AI-generated.
- **2026-07-13 — Session 3: conversation state machine & menu router.**
  Numbered main menu (plain text, sandbox-safe) with per-item stubs; FSM
  state in a `ConversationStore` (Redis for deployments, in-memory fallback
  for Redis-less dev), 48h TTL, clinic-scoped keys; two-step reception
  handoff proves cross-message state; fallback text for unmatched input;
  unknown states self-heal to the menu.
- **2026-07-13 — Session 2: source-tracked entry & patient identity.**
  `[ref:source-campaign]` parser (stripped from anything displayed); first
  contact creates the patient with first-touch attribution, records `service`
  consent (verbatim message as evidence) and audit events before any reply;
  returning patients recognized without duplicates. `InboundMessage.recipient`
  added for tenant resolution; `scripts/create_clinic.py` operator CLI.
- **2026-07-13 — Session 1: persistence foundations.** SQLAlchemy + Alembic;
  `Clinic`/`Patient`/`ConsentRecord`/`AuditLogEntry` models; migration 0001
  with Postgres row-level security (fail-closed session-variable pattern);
  clinic-scoped repository layer; append-only audit log; docker-compose
  (Postgres 16 + Redis 7); docs/architecture.md.
- **(earlier, in chat) — Session 0: walking skeleton.** Provider-agnostic
  `MessagingChannel` adapter + `TwilioChannel`, echo handler, FastAPI
  `/webhook/twilio` with signature validation, adapter tests. Imported into
  this repo on 2026-07-13.
