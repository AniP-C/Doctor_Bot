# Changelog

One line per completed build session (see docs/BUILD_SESSIONS.md §4 for the
detailed session log).

- **2026-07-23 — Session 6 completed: booking submenu + day-then-slot +
  reschedule/cancel (user-requested).** Tapping "Book appointment" now opens a
  **New / Reschedule / Cancel** submenu instead of jumping to a flat same-day
  slot list. Every path picks a **day first** (Today / Tomorrow / Choose
  another date → up to 7 available days), then shows **only that day's** slots,
  paged 8-at-a-time with a "More times" row so a list never exceeds the
  WhatsApp 10-row cap. Slot selection now **confirms before booking** ("Thu 25
  Jul, 10:00am — confirm?"). **Reschedule UPDATES the one appointment row**
  (status `rescheduled`, never a duplicate), cancels the old 24h reminder and
  schedules a fresh one for the new time, and confirms "Moved from … to …".
  **Cancel requires an explicit yes**, marks the row cancelled, stops its
  reminder, then offers to book a new one. A patient with nothing to
  reschedule/cancel is routed into the New flow rather than hitting a dead
  end, and **every step has a "Back to menu" escape**. **One active
  appointment per patient is enforced** — tapping "New appointment" when one
  already exists no longer books a duplicate; it surfaces the existing
  appointment and steers to reschedule/cancel (regression caught in pilot;
  covered by an interactive-tap test since real WhatsApp sends taps, not typed
  digits). Dashboard **Review queue** gains an inline **Reply** action so staff can answer a patient's
  unanswered question straight from the queue (posts to `/internal/messages`,
  same consent gate and audit trail). No new migrations — reschedule already
  updated the existing row. Handler stays behind the `MessagingChannel`
  interface (no Twilio specifics).
- **2026-07-23 — Session 9b: medicine-reminder UX + patient history
  (user-requested).** Dashboard regimen form rebuilt: tappable Hindi/Hinglish
  instruction chips (multi-select, "+ Add your own" saved per-clinic),
  frequency picker with editable default times, duration quick-select
  (3/5/7/10/14/custom) with a computed end date, and the **dose (mg) field
  removed** (now optional everywhere; migration 0007). Post-dose **adherence
  check-ins**: after each medicine reminder sends, a low-key "did you take
  it?" goes out ~45 min later; a patient "OK/haan/liya" is logged confirmed,
  silence becomes no_response — and the reply re-opens the free 24h WhatsApp
  window (dual purpose, commented so it isn't dropped). **Patient history
  view**: editable name/age/phone, all regimens with active/past + adherence
  status, add prescription (manual text + optional attachment, no OCR), add
  follow-up (optional date/note), and report upload reworked to a
  **notification-only doorbell** (master-plan guardrail #1 — report content
  never travels over WhatsApp). New tables: adherence_checkins, prescriptions,
  follow_ups, clinic_instruction_hints.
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
