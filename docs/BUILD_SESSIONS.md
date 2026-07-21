# BUILD_SESSIONS.md — Execution Brief for Fable 5

> **What this file is:** a session-by-session task list that turns
> `clinic-whatsapp-bot-plan.md` into concrete, buildable chunks. Each session
> is sized to be done in one sitting by an AI coding agent, with a clear
> "done when" check, so state survives across sessions even if context resets.
>
> **How to run a session:**
> 1. Give the agent this file + `clinic-whatsapp-bot-plan.md` + the repo.
> 2. Say: *"Continue from the first unchecked session in BUILD_SESSIONS.md.
>    Do only that session. Stop and report when its acceptance criteria pass."*
> 3. When it's done: check the box in §1, add a line to `CHANGELOG.md`, commit.
> 4. Start a fresh session for the next task. Don't batch multiple sessions
>    into one sitting — that's how scope creep and half-finished flows happen.
>
> **Non-negotiables that apply to every session** (full detail in the master
> plan §2): never put a diagnosis/result in the message body; log consent
> before messaging; honor STOP instantly; clinic-scoped data everywhere
> (`clinic_id` on every row); AI never diagnoses; hardcoded facts (timings,
> address, services) are never AI-generated.
>
> **Channel:** Twilio for all sessions below. Every handler talks only to the
> `MessagingChannel` interface (`app/channels/base.py`) — never import Twilio
> types outside `app/channels/`. This is what makes Session 14 (Meta) a
> config swap instead of a rewrite.

---

## 1. Session map

| # | Session | Depends on | Size | Status |
|---|---|---|---|---|
| 0 | Repo bootstrap & channel adapter | — | M | ✅ Done |
| 1 | Persistence foundations (tenants, consent, audit) | 0 | M | ✅ Done |
| 2 | Source-tracked entry & patient identity | 1 | S | ✅ Done |
| 3 | Conversation state machine & menu router | 2 | M | ✅ Done |
| 4 | Clinic profile & static Q&A | 3 | S | ✅ Done |
| 5 | Free-text intent fallback (rule-based v1) | 3 | S | ✅ Done |
| 6 | Appointment booking & reschedule | 3, 4 | M | ✅ Done |
| 7 | Reminder & scheduling engine | 1 | M | ✅ Done |
| 8 | Medicine reminders (structured entry) | 7 | S | ✅ Done |
| 9 | Prescription PDF delivery | 1 | S | ⬜ |
| 10 | Report-ready notification + portal stub | 1 | M | ⬜ |
| 11 | Review flow | 6 or 10 | S | ⬜ |
| 12 | Utility broadcast campaigns | 1, 7 | M | ⬜ |
| 13 | Multilingual menu v1 (EN/HI/Hinglish) | 3 | M | ⬜ |
| 14 | Meta Cloud API adapter (parity proof) | 0 | M | ⬜ |
| 15 | Compliance & hardening pass | all above | M | ⬜ |

Sizes are rough: **S** = under an hour of agent work, **M** = a focused session, **L** = consider splitting further if it turns out that big.

> **2026-07-21 — out-of-band improvement pass** (user-requested, logged as
> "Session 9" in CHANGELOG.md but distinct from the table's Session 9 spec):
> Redis removed (SQLite + in-memory + one worker is now the blessed infra),
> combined `logs/bot.log`, tappable list/button menus, optional Gemini
> intent fallback, and a staff dashboard with report-file sending
> (`/internal/reports` → `media/` → WhatsApp media). This pre-builds chunks
> of table-Sessions 9/10 — when running those, first reconcile their specs
> against what now exists.

---

## 2. Session specs

Each spec below is self-contained: goal, what already exists that it builds on, exact scope, explicit non-scope (to stop drift), and how to know it's done.

### Session 0 — Repo bootstrap & channel adapter ✅ Done

**What exists:** `app/config.py`, `app/channels/{base,twilio_channel,factory}.py`, `app/handlers/echo.py`, `app/main.py` with `POST /webhook/twilio`, `tests/test_twilio_channel.py`. A message sent to the Twilio sandbox gets echoed back through `TwilioChannel.send()`.

Nothing to do here — this is the foundation every later session builds on. Do not re-scaffold it.

---

### Session 1 — Persistence foundations

**Goal:** Postgres is wired up with the tenant/consent/audit backbone. No patient-facing behavior changes yet.

**Scope:**
- Add SQLAlchemy + Alembic. `app/db.py` (engine/session), `alembic/` migrations dir.
- Models (`app/models/`):
  - `Clinic`: id, name, whatsapp_number, timezone, created_at.
  - `Patient`: id, clinic_id (FK), phone_e164, name (nullable), preferred_language (nullable), source (nullable), campaign (nullable), created_at.
  - `ConsentRecord`: id, patient_id, clinic_id, consent_type (`service` | `marketing`), granted_at, revoked_at (nullable), channel, raw_context (text — what triggered it).
  - `AuditLogEntry`: id, clinic_id, patient_id (nullable), event_type, payload (JSON), created_at. Append-only — no update/delete path in code.
- Every table has `clinic_id`; add a Postgres **row-level security** policy scoped to `clinic_id` (document the session-variable pattern used to set the active tenant per request).
- A tiny repository/service layer (`app/repositories/`) so handlers don't write raw SQL inline.
- Local dev: `docker-compose.yml` with Postgres + Redis.

**Out of scope:** no UI, no admin screens, no actual consent-capture flow yet (that's implicit in Session 2's patient creation — just build the table and a `record_consent()` helper here).

**Done when:** migrations run clean on a fresh DB; a unit test creates a `Clinic` + `Patient` + `ConsentRecord` + `AuditLogEntry` and reads them back scoped correctly; RLS policy exists and is documented in `docs/architecture.md`.

---

### Session 2 — Source-tracked entry & patient identity

**Goal:** know whether a new conversation came from a QR code or the website, and recognize returning patients.

**Scope:**
- Parse a `[ref:source-campaign]` token from the end of the inbound text (regex, e.g. `\[ref:([\w-]+)\]$`). Split `source` (`qr` / `web`) from `campaign` (`reception`, `booking`, `eyecamp-nov`, etc.) — agree on a simple encoding like `qr-reception` → source=`qr`, campaign=`reception`.
- On first contact from a phone number: create the `Patient` row, store `source`/`campaign` as **first-touch** (never overwritten later), log an `AuditLogEntry` (`event_type=patient_created`), and record a `service` `ConsentRecord` (the act of messaging in is the consent event — note the exact legal wording to use is a Session 15 compliance-review item, not a blocker here).
- On repeat contact: look up by `phone_e164` + `clinic_id`, load existing patient, no new consent record.
- Strip the `[ref:…]` token before anything is echoed back or logged for display purposes (keep it in `raw` for debugging).
- Replace `handlers/echo.py`'s naive echo with this identity resolution, still ending in a plain-text acknowledgement (the real menu is Session 3).

**Out of scope:** the Click-to-WhatsApp `referral` object handling (that's a Meta-only mechanism, revisit if/when doing paid ads — not needed for Twilio).

**Done when:** a fresh number with `Hi Dr Mehra [ref:qr-reception]` creates a patient with `source=qr, campaign=reception`; the same number messaging again is recognized as returning and doesn't duplicate; a message with no token still works (source/campaign stay null).

---

### Session 3 — Conversation state machine & menu router

**Goal:** patients navigate a numbered menu instead of getting an echo; multi-step flows have somewhere to keep state.

**Scope:**
- `ConversationState` in Redis, keyed by `clinic_id:phone`, e.g. `{"state": "main_menu", "context": {...}}`. TTL it (e.g. 48h) so abandoned conversations don't linger forever.
- Since the Twilio sandbox has no interactive lists/buttons, build the **main menu as numbered plain text**:
  ```
  1. Book / reschedule appointment
  2. Clinic timings & address
  3. Services offered
  4. My medicine reminders
  5. Report status
  6. Talk to reception
  ```
  Patient replies with a digit (or the agent should tolerate "1", "one", minor variants) → router dispatches to the matching handler stub (Sessions 4–11 fill these in for real; for now stub anything not yet built with "Coming soon").
- A **router module** (`app/handlers/router.py`) that: loads state → if in a menu, matches the digit → else falls through to free-text intent (Session 5 stub: "Sorry, I didn't get that — reply with a number from the menu, or type 'help'").
- New/returning patients from Session 2 land in `main_menu` state with a greeting (`Hi {name}, welcome to {clinic.name}. What would you like to do?` — omit name if unknown yet).

**Out of scope:** the actual booking/reminder/report logic behind each menu item — this session is purely the shell + state machine. Interactive list/button messages — defer until on a registered sender (note this as a Track B upgrade in a code comment).

**Done when:** messaging the sandbox shows the menu; replying `2` routes to a (stubbed) handler distinctly from replying `4`; state persists across two separate messages (i.e., a two-step stub flow proves the FSM works); unmatched input gets the fallback text, not a crash.

---

### Session 4 — Clinic profile & static Q&A

**Goal:** menu items 2 and 3 answer from real, hardcoded-per-clinic data — never AI-generated.

**Scope:**
- `ClinicProfile` model (or extend `Clinic`): timings (structured, e.g. per-weekday open/close), address, a `services` list (name + short description each).
- A seed script / fixture to populate one clinic's real profile for the pilot.
- Wire menu items "Clinic timings & address" and "Services offered" to read from this table and format a plain-text reply.
- Simple admin path to edit this (a CLI command or a protected internal endpoint is enough for POC — no dashboard UI needed yet).

**Out of scope:** the clinic dashboard UI (Phase 3 per the master plan) — a script/endpoint is sufficient here.

**Done when:** replying `2` or `3` returns the seeded clinic's actual data, correctly formatted, sourced from the DB (not hardcoded in the handler).

---

### Session 5 — Free-text intent fallback (rule-based v1)

**Goal:** anything typed outside the menu gets a sensible response instead of "didn't get that" every time.

**Scope:**
- A small rule-based matcher (keyword/regex, no LLM yet) covering the highest-frequency free-text queries: greetings, "timings"/"address"/"location", "services", thanks/bye. Route matches to the same Session 4 data where applicable.
- Anything unmatched: fall back to "Sorry, I couldn't find that — reply with a number from the menu, or type 'reception' to talk to a person," and log the unmatched message (for later review of what people actually ask — feeds the v2 LLM intent layer).
- Define the seam now even if unused: an `IntentClassifier` interface with a `RuleBasedClassifier` implementation, so an `LLMClassifier` can be dropped in later without touching the router (mirrors the channel-adapter pattern).

**Out of scope:** any actual LLM call. This session is 100% deterministic on purpose — cheap, fast, and safe for a health product.

**Done when:** the covered keywords route correctly from free text (not just the menu digit); unmatched text logs to a queryable place and gives the fallback reply; `IntentClassifier` interface exists and `RuleBasedClassifier` is the only implementation wired in.

---

### Session 6 — Appointment booking & reschedule

**Goal:** the actual booking flow, multi-step, state-machine-driven.

**Scope:**
- `Appointment` model: id, clinic_id, patient_id, slot_start, slot_end, status (`booked`/`rescheduled`/`cancelled`/`completed`), created_at.
- A simple `AvailableSlot` source — for POC, a generated set of slots from the clinic profile's hours (real calendar integration is a later upgrade, note it as such).
- Flow: menu item 1 → show next N available slots numbered → patient picks a number → confirm → create `Appointment` → send confirmation. Reschedule: look up existing upcoming appointment(s) for the patient, offer cancel/reschedule, same slot-picking sub-flow.
- Log every booking/reschedule/cancel to the audit log.

**Out of scope:** payment collection, EMR/calendar sync (Phase 3 item), interactive buttons (numbered text again, consistent with Session 3).

**Done when:** a patient can book a slot end-to-end via numbered replies, receives a confirmation, can come back later and reschedule/cancel, and the DB reflects the correct state at each step.

---

### Session 7 — Reminder & scheduling engine

**Goal:** a generic, reusable way to schedule a WhatsApp message for the future. This is infrastructure — Sessions 8, 11, 12 all build on it.

**Scope:**
- Add **Celery + Redis** (broker) + **Celery Beat** for periodic checks, *or* start with **APScheduler** in-process if you want to defer the Celery worker/infra setup — note in `docs/architecture.md` which was chosen and why (this is a real ADR-worthy decision, log it).
- A `ScheduledReminder` model: id, clinic_id, patient_id, kind (`appointment` / `medicine` / `follow_up` / `broadcast`), payload (JSON — message text or template ref), send_at, status (`pending`/`sent`/`failed`/`cancelled`).
- A worker task that: finds due reminders → sends via `get_channel().send()` → marks status → logs to audit log. Idempotent (don't double-send if the task runs twice).
- Hook the **appointment confirmation from Session 6** to also schedule a reminder (e.g. 24h before `slot_start`) — this proves the engine works against a real caller, not just in isolation.

**Out of scope:** medicine-specific scheduling logic (recurring daily doses) — that's Session 8, which will reuse this engine, not rebuild it.

**Done when:** booking an appointment via Session 6 results in a `ScheduledReminder` row; running the worker against a past-due reminder actually sends the WhatsApp message and flips status to `sent`; re-running the worker doesn't re-send it.

---

### Session 8 — Medicine reminders (structured entry)

**Goal:** receptionist enters a patient's medicine + dose + schedule; the engine reminds the patient on time, repeatedly.

**Scope:**
- `MedicineRegimen` model: id, clinic_id, patient_id, medicine_name, dose, frequency (e.g. `times_per_day` + specific times, or a cron-like spec), start_date, end_date (nullable), entered_by (receptionist identifier), created_at.
- An internal endpoint (no need for a UI yet — a simple authenticated POST is enough for POC) for receptionists to create/edit a regimen.
- On creation, generate the recurring `ScheduledReminder` rows (or compute them just-in-time via Celery Beat, whichever fits your Session 7 choice) for the regimen's duration.
- Reminder message: medicine name + dose + a light "take with food" style note *only if provided by the receptionist* — never AI-inferred.

**Out of scope:** prescription OCR / photo-based entry (explicitly deferred to v2 per the master plan — do not build this yet even as a stretch goal).

**Done when:** creating a regimen via the endpoint results in the correct number of future reminders at the right times; the patient receives them via the Session 7 engine; ending a regimen early stops future sends.

---

### Session 9 — Prescription PDF delivery

**Goal:** deliver a prescription document to the patient over WhatsApp.

**Scope:**
- S3-compatible private bucket wired up (or local disk + a stub interface for POC if cloud isn't set up yet — keep the storage access behind an interface so swapping to real S3 later is clean).
- An internal upload endpoint (receptionist/doctor-facing) that stores the PDF against a `Prescription` record (id, clinic_id, patient_id, file_ref, created_at).
- Send it to the patient as a WhatsApp media message (Twilio supports outbound media via a media URL parameter — check current Twilio media-sending parameters when implementing, media content types are whitelisted).
- Confirm the PDF is expected to already contain the doctor's registration number, signature, and patient details per Telemedicine Guidelines 2020 — this is a content responsibility of the clinic, not something the app auto-fills, note this in a comment.

**Out of scope:** the OCR/auto-drafting of regimens from the prescription (that's the v2 differentiator, Session 8 stays structured-entry-only).

**Done when:** uploading a PDF via the endpoint results in the patient receiving it as a WhatsApp attachment; the file is never served from a public URL — access is mediated by the app.

---

### Session 10 — Report-ready notification + portal stub

**Goal:** the compliance-critical flow — notify without disclosing content in-chat.

**Scope:**
- `Report` model: id, clinic_id, patient_id, file_ref, status (`ready`/`viewed`), created_at.
- On report upload (internal endpoint, same pattern as Session 9), send **only**: "Your report is ready. View it securely: {link}" — never content, never a summary, in the message body.
- A minimal patient portal: a single page behind **OTP login** (phone-based OTP is enough for POC) that resolves the link and shows the report file. Even a bare FastAPI + server-rendered template page is fine for the pilot — full Next.js app is a later polish pass.
- Explicitly stub, but don't build, the AI-summary feature: leave a clearly marked `# TODO (v2, Phase 4 per master plan): doctor-reviewed AI summary goes here, never before doctor sign-off` comment in the portal view code so it's not forgotten and not accidentally started early.

**Out of scope:** the AI summary itself — this is a hard boundary per the master plan's guardrails, do not implement it in this session even partially.

**Done when:** uploading a report sends only the doorbell message (verify by inspecting the actual WhatsApp payload sent — no diagnosis text anywhere in it); the link requires OTP before showing the file; an unauthenticated request to the file URL fails.

---

### Session 11 — Review flow

**Goal:** post-visit, ask for a star rating and branch.

**Scope:**
- For POC, trigger this manually (an internal endpoint: "mark appointment completed, kick off review flow") rather than requiring EMR/calendar integration — hook it to `Appointment.status = completed` from Session 6 if convenient, otherwise a standalone trigger.
- Ask for a 1–5 star rating via numbered reply.
- Low ratings: reply "Thanks for the feedback, we'll improve" and log the rating (store any free-text comment if they add one).
- High ratings: reply with the clinic's Google review link. **Confirm the exact star boundary with the founder before finalizing** (default: 1–3 thanks-only, 4–5 redirect, unless told otherwise) — document whichever is chosen in a code comment.
- `Review` model: id, clinic_id, patient_id, appointment_id (nullable), rating, comment (nullable), redirected_to_google (bool), created_at.

**Out of scope:** actually posting anything to Google — this only sends the patient a link to click themselves.

**Done when:** both branches produce the correct reply and a `Review` row with the right `redirected_to_google` flag; the exact star boundary is confirmed and documented in a code comment.

---

### Session 12 — Utility broadcast campaigns

**Goal:** clinic can push a one-to-many operational notice (closure, camp reminder) to opted-in patients.

**Scope:**
- `Broadcast` model: id, clinic_id, message_text, segment_filter (JSON — e.g. "all patients" or "patients with source=qr-eyecamp-nov"), status, scheduled_at (nullable — immediate if null), created_at.
- `BroadcastRecipient` model: broadcast_id, patient_id, status (`pending`/`sent`/`failed`), sent_at.
- An internal endpoint to create a broadcast against a segment; fan-out uses the Session 7 scheduling engine (or sends immediately if `scheduled_at` is null) — reuse, don't reimplement, the send/mark-status logic.
- **Only send to patients with an active `service`-type consent record** (Session 1) that haven't opted out (Session 15 formalizes opt-out, but check the flag here regardless — build defensively).

**Out of scope:** marketing-category broadcasts, marketing-specific opt-in, and quality-rating monitoring — explicitly deferred to Phase 3 per the master plan. This session is utility-only (closures, already-opted-in operational pings).

**Done when:** creating a broadcast against a segment enqueues and sends to exactly the matching, consented patients; a patient who opted out (if Session 15 exists yet, otherwise a manually-flagged test patient) is excluded and that exclusion is logged.

---

### Session 13 — Multilingual menu v1 (EN/HI/Hinglish)

**Goal:** the fixed set of menu/canned strings exist in three languages, and each patient gets replies in their detected/stored preference.

**Scope:**
- A small `Locale` layer: string keys → `{en, hi, hinglish}` values for every canned message (menu, confirmations, clinic-info template, error fallbacks). Store as a structured file (JSON/YAML), not scattered string literals.
- Language detection heuristic on first message (script-based check for Devanagari vs Latin is a reasonable first pass for hi vs en/hinglish; Hinglish vs English is fuzzier — a simple keyword-list heuristic is acceptable for v1, document its limits).
- Store `Patient.preferred_language` (from Session 1's schema) on first detection; don't re-detect every message — but allow an explicit "switch to Hindi" style command to override it.

**Out of scope:** the full v1 pipeline described in the master plan (detect → translate free text to English for NLU → reply → translate back) — that needs an LLM/translation layer and is explicitly a later phase. This session only covers the fixed canned-string set, not free-text translation.

**Done when:** a patient whose first message is in Devanagari script gets the Hindi menu; an English-first patient gets English; the same patient's later messages keep using their stored preference without re-detecting each time.

---

### Session 14 — Meta Cloud API adapter (parity proof)

**Goal:** prove the adapter promise — add Meta as a second implementation without touching any handler.

**Scope:**
- `app/channels/meta_channel.py`: `MetaCloudChannel(MessagingChannel)` implementing `parse_inbound`, `send`, `verify_signature` against the Graph API's webhook/message shape (addressing via `phone_number_id`, not `whatsapp:+E164`).
- Extend `app/channels/factory.py` with the `meta` branch (already stubbed as a comment from Session 0).
- Add Meta env vars per the master plan §3 (`WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET`).
- Test against Meta's free test number (Track C in the master plan §6) — this needs a Meta developer account and test WABA, but no business verification for this proof.
- **Critical check:** confirm zero changes were needed in `app/handlers/` or any model — if any handler needed touching, that's a sign the interface leaked a Twilio-specific assumption; fix the interface, not the handler.

**Out of scope:** actually cutting the pilot over to Meta (that's a Phase 2 business decision per the master plan, not a coding task) — this session just proves the path works.

**Done when:** flipping `CHANNEL_PROVIDER=meta` in env, restarting, and messaging Meta's test number produces the same menu/behavior as Twilio, using the exact same handler code.

---

### Session 15 — Compliance & hardening pass

**Goal:** close the gaps every prior session deliberately deferred, before real patient data flows through this.

**Scope:**
- Formalize opt-out (STOP): any inbound message matching stop/unsubscribe (in EN/HI/Hinglish per Session 13) immediately revokes consent, halts all scheduled reminders/broadcasts for that patient, and confirms via a final message.
- Review every audit-log event type introduced across Sessions 1–14 for completeness (consent granted/revoked, booking, reminder sent, report accessed, broadcast sent, review submitted).
- Secrets review: confirm nothing (Twilio auth token, DB creds, S3 keys) is hardcoded or logged anywhere.
- Confirm row-level security (Session 1) is actually enforced on every query path added since, not just the original tables.
- Write `docs/compliance.md` per the master plan §5 template: consent model as implemented, DPA status placeholder, sub-processor list (Twilio, hosting, Redis, S3, LLM if any), retention schedule.

**Out of scope:** legal sign-off itself (that's the founder's job with an actual lawyer) — this session makes the system technically ready for that review, it doesn't substitute for it.

**Done when:** sending "stop" from a test number halts everything scheduled for that patient and is logged; `docs/compliance.md` exists and matches what's actually implemented (not aspirational).

---

## 3. Explicitly deferred to v2 (do not build early, even opportunistically)

Per the master plan §4 Phase 4 and scattered "out of scope" notes above — repeated here as one list so no session accidentally reaches for these:

- AI-generated report summaries in the portal (doctor-reviewed only, once the workflow for doctor sign-off exists).
- Prescription OCR / photo-based medicine entry (structured entry only until then).
- Full free-text translation pipeline (detect → translate → NLU → reply → translate back).
- Marketing-category broadcasts, marketing opt-in, quality-rating monitoring.
- EMR/HMIS integration.
- Meta Tech Provider + Embedded Signup multi-tenant onboarding (Session 14 proves single-tenant parity only).
- AI triage ("is this normal after surgery?").
- Clinic dashboard UI, patient portal polish beyond the OTP-gated stub.

---

## 4. Session log

_Append a line each time a session completes — date, what changed, anything the next session should know._

| Date | Session | Notes |
|---|---|---|
| | 0 | Walking skeleton built in chat: adapter + echo + tests. |
| 2026-07-13 | 1 | SQLAlchemy+Alembic; Clinic/Patient/ConsentRecord/AuditLogEntry; RLS in migration 0001 (fail-closed GUC pattern, `clinics` registry exempt — see docs/architecture.md); repositories; docker-compose (PG16+Redis7). Tests green on SQLite; RLS tests gated on `TEST_POSTGRES_URL` (no Docker on dev machine — run them once Postgres is reachable). Next session: use `tenant_session()` + `repositories.*`, emit `patient_created`/`consent_granted` audit events. |
| 2026-07-13 | 2 | `source_token.py` parser + `identity.py` handler replace echo; first contact = patient + `service` consent (raw first message kept as evidence) + audit events, committed BEFORE the ack is sent; repeat contact recognized, first-touch source/campaign never overwritten. Added `InboundMessage.recipient` (inbound `To` → tenant) — **Session 14 note:** Meta adapter must populate it. `scripts/create_clinic.py` seeds the tenant; unmatched recipient numbers are dropped. Session 3: replace the ack with the menu + Redis FSM; reuse `parse_source_token().cleaned_text` before intent matching. |
| 2026-07-13 | 3 | `app/conversation/` store (Redis impl + in-memory fallback via `CONVERSATION_STORE=memory` — dev machine has no Redis; interactive lists deferred to Track B per spec, numbered text used). `router.py` is now the webhook entry (identity → FSM → dispatch); menu items 1–5 stubbed distinctly, item 6 = two-step reception handoff (audit `reception_handoff_requested`, message id only). Unknown states self-heal to menu. Sessions 4/5/6 replace stubs: items 2/3 read the clinic profile; the fallback branch in `router._route()` is where the `IntentClassifier` plugs in. Dev machine now has `.env` (Twilio creds verified, SQLite DB, sandbox clinic "Demo Clinic" seeded). |
| 2026-07-13 | 4 | `clinic_profiles` table (migration 0002, RLS'd; PK=clinic_id): `timings` JSON supports split shifts, `services` name+description, `address`. Menu 2/3 now DB-backed via `handlers/clinic_info.py` (grouped days, 12h clock, bulleted services — digits stay reserved for the menu); graceful "not listed yet" fallbacks. Admin path = `scripts/set_clinic_profile.py` (validates loudly, partial edits OK, prints patient-visible preview); `scripts/example_profile.json` is the shape to copy. Local Demo Clinic seeded. Session 5: route free-text "timings/address/services" to the same `clinic_info` formatters — don't duplicate them. Live sandbox verified end-to-end (ngrok gotcha: URL changes on restart → update `.env` PUBLIC_BASE_URL **and** Twilio console, path must be `/webhook/twilio`). |
| 2026-07-13 | 5 | `app/intent/` seam (`IntentClassifier` ABC + `RuleBasedClassifier`, factory mirrors channels) wired into `router._route()`'s fallback branch. Prioritized regexes: RECEPTION→TIMINGS→SERVICES→THANKS→GREETING (greeting = whole-message only, so "hi, timings?"→timings). TIMINGS/SERVICES reuse `_profile_reply` (menu 2/3 path); RECEPTION enters the item-6 handoff. Misses → `unmatched_messages` (migration 0003, RLS'd; separate from audit on purpose — raw text must be retention-deletable, Session 15). Fallback copy updated per spec (mentions 'reception'). No-state messages still greet+menu (not classified) — ADR in architecture.md. Session 13 note: keyword lists are EN + a few romanized-HI words; locale layer replaces them. |
| 2026-07-13 | 6 | `appointments` table (migration 0004, RLS'd; UTC storage, display in clinic tz via `app/timeutil.py`). Slots computed from `clinic_profiles.timings` (`app/scheduling/slots.py`, 30-min, no calendar sync — Phase 3 seam). Flow states `booking_pick_slot`/`booking_confirm`/`booking_manage` in `handlers/booking.py`; router passes full clinic/patient objects now. Availability re-checked at confirm (race → re-offer). One active appointment per patient (POC model); reschedule updates the row. Audit: appointment_booked/rescheduled/cancelled. Session 7 hooks: `booking._on_confirmed` / `_on_cancelled` are the marked seams for reminder scheduling/cancellation. |
| 2026-07-13 | 7 | **ADR: APScheduler in-process** (no Redis/Docker on dev; Celery upgrade reuses `send_due_reminders()` as task body — see architecture.md). `scheduled_reminders` (migration 0005, RLS'd; `ref_id` links cause → pending sends). Engine iterates clinic registry then per-clinic tenant_session (no BYPASSRLS worker role); consent re-checked at send time; idempotent by status, per-reminder commits; `failed` terminal (no auto-retry v1). Booking hooks live: confirm schedules 24h-lead reminder, reschedule swaps it, cancel kills it. Poller starts in FastAPI lifespan (`SCHEDULER_ENABLED`, 60s). Sandbox note: out-of-window sends need templates (Track B). |
| 2026-07-13 | 8 | `medicine_regimens` (migration 0006, RLS'd) + `/internal` staff API (`app/internal_api.py`, shared bearer token `INTERNAL_API_TOKEN`, unset→503; per-user auth = Phase 3). Create expands clinic-local `times` into UTC reminder rows at entry (horizon cap 30d, `horizon_capped` flag in response; rolling top-up = Celery-upgrade TODO); requires active service consent (409). `/end` stops future sends. Note verbatim-only in texts; medicine names kept OUT of audit payloads (clinical content). Menu item 4 stays a stub — patient-facing regimen list wasn't in scope. |
| | | |
