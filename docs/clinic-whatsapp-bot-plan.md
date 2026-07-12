# Clinic WhatsApp Assistant — Build Plan & Living Document

> **Purpose of this document:** the single source of truth for what we are building, how, in what order, and with what.
> Keep it updated. Every major decision, scope change, or compliance choice gets recorded here (see §7).
> **Status:** Draft v0.2 · **Owner:** _[you]_ · **Last updated:** _[date]_
>
> **Channel decision:** POC runs on **Twilio (WhatsApp Sandbox → registered sender)**. Architecture stays provider-agnostic so we can migrate to **Meta Cloud API direct** for v1/scale without rewriting business logic. See §3 and §6.

---

## 1. Product in one paragraph

A multi-tenant WhatsApp assistant for clinics (India-first) that handles the patient relationship around a visit: appointment booking and reminders, clinic info, medicine-routine reminders, report-ready notifications, prescription delivery, follow-ups, and review collection. Each clinic runs on its own dedicated WhatsApp Business number under our platform. Patients interact via a menu-first bot with free-text fallback, in English / Hindi / Hinglish.

The defensible edge is **compliant, doctor-reviewed AI report explanations** delivered behind authentication — not a generic "WhatsApp for clinics" tool (that market is crowded: AiSensy, Wati, Gupshup, MedKyo, etc.).

---

## 2. Non-negotiable guardrails (these constrain every phase)

These are decided, not open questions. Build around them.

1. **Never put a clinical result or diagnosis in the WhatsApp message body.** Use a "report ready — tap to view securely" doorbell; the content lives behind auth in our portal. (WhatsApp Business Policy restricts telemedicine/health data in chat; India's DPDP Act treats health data as high-risk, penalties up to ₹250 crore.)
2. **Explicit, logged, timestamped consent** before messaging any patient. WhatsApp-messaging consent is separate from any other consent, and separate again for marketing vs service messages.
3. **Instant, auditable opt-out** (STOP) honored immediately.
4. **The clinic is the data controller; we are the data processor.** We need a signed DPA per clinic and a documented sub-processor list (Meta, hosting, LLM provider, etc.).
5. **Data residency:** host patient data in an India region (AWS `ap-south-1` Mumbai or equivalent). Encrypt at rest and in transit.
6. **AI never diagnoses.** Report summaries and any triage are drafts for a human/doctor to review, clearly labelled "not medical advice."
7. **One dedicated WhatsApp number per clinic** (not a personal number, not one shared number for all clinics).

---

## 3. Tech stack ("what to use")

Chosen for: fast POC, clean path to multi-tenant, India hosting, strong async/scheduling (reminders are the core), and an isolated AI layer.

| Layer | Choice | Why / notes |
|---|---|---|
| **Messaging channel (POC)** | **Twilio** — WhatsApp Sandbox → registered sender | Fastest start: send in minutes, no Meta Business verification needed to prototype. Twilio adds a per-message fee (see §8) and the sandbox has limits, but for POC volume it's negligible. |
| **Messaging channel (v1/scale)** | Meta **WhatsApp Cloud API** (direct) + **Tech Provider + Embedded Signup** | Cheaper at scale (no Twilio markup), newest features first, clean multi-tenant onboarding. Migration target — not a rewrite because of the adapter below. |
| **Channel adapter (build this now)** | Provider-agnostic **`MessagingChannel` interface** | The one non-obvious must-do. Twilio and Meta differ in addressing (`whatsapp:+E164` vs `phone_number_id`), send API (TwiML/Programmable Messaging vs Graph API JSON), webhook payload shape, and template management. Wrap all of it behind one interface with two implementations (`TwilioChannel`, `MetaCloudChannel`). Business logic only ever talks to the interface. Swapping providers = swap the adapter + config. |
| **Backend / API** | **Python + FastAPI** _(decided)_ | Webhook handling, template sends, business logic. Async-native, fastest to build against with an AI coding agent, native fit with the AI/LLM layer below. |
| **Database** | **PostgreSQL** (AWS RDS, Mumbai) | Patients, appointments, consents, templates, audit log. Multi-tenant via a `clinic_id` on every row + Postgres **row-level security**. |
| **Cache / state / queue backend** | **Redis** | Conversation state (FSM), rate limiting, and the job queue backend. |
| **Job scheduling** | **Celery + Redis (+ Celery Beat)** for recurring/delayed jobs _(or simpler **APScheduler** in-process for the POC, upgrade to Celery when running multiple clinics/workers)_ | Delayed jobs for reminders, medicine schedules, follow-ups, scheduled broadcasts. Python-native replacement for BullMQ now that the backend is FastAPI. Consider **Temporal** later if flows get complex. |
| **Conversation state** | DB-backed **finite state machine** (e.g. `state: awaiting_reschedule_date`) in Redis + Postgres | WhatsApp is stateless per message; multi-step flows need explicit state. |
| **AI layer** | LLM API (Claude / GPT) behind its **own service boundary** with guardrails | Intent detection, translation, and (later) doctor-reviewed report summaries. Never called directly from the chat path without guardrails. |
| **Media / documents** | **S3-compatible object storage** (Mumbai region), encrypted, private | Prescriptions, reports. Served only through the authenticated portal, never as a public link in chat. |
| **Patient portal** | **Next.js** web app with **OTP login** | Where "report ready" links resolve. Shows report + (later) AI summary behind auth. |
| **Clinic dashboard** | **Next.js / React** | Clinic profile setup, patient list, reminders, broadcast composer, analytics (no-show reduction, review growth). |
| **Hosting** | Containers (**Docker**) on AWS **ECS/Fargate** (or Render/Railway for POC), region `ap-south-1` | India residency. Start simple, scale later. |
| **Secrets** | AWS **Secrets Manager** / Parameter Store | Never store the Meta token/app secret in plaintext or in the repo. |
| **Observability** | Structured logging + **Sentry** + an immutable **audit log** table | Audit log is a DPDP requirement, not optional. |

**Environment variables — keyed by provider so the adapter picks the right one:**
- Shared: `CHANNEL_PROVIDER` (`twilio` | `meta`), plus DB/Redis/LLM keys.
- **Twilio (POC):** `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM` (sandbox `whatsapp:+14155238886`, or your registered sender later).
- **Meta (v1):** `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN` (you invent this), `WHATSAPP_APP_SECRET`.

---

## 4. Phased roadmap

### Phase 0 — Foundations & compliance scaffolding _(before any patient touches it)_
- Tenant model (`clinic_id` everywhere, row-level security).
- Consent + opt-out data model and audit-log table.
- Secrets management, encrypted storage, India-region hosting.
- Webhook skeleton (verify handshake + inbound message parser).
- **Exit criteria:** a message can be received, attributed to a clinic, and logged with consent status — nothing sent yet.

### Phase 1 — POC on Twilio Sandbox _(single clinic, minutes to first message)_
_Build against the `MessagingChannel` interface with `TwilioChannel` behind it. Testers join the sandbox with a keyword (see §6). Note the sandbox constraints: shared Twilio-branded number, session expires 3 days after each join (rejoin to keep testing), 1 msg / 3 sec, and no custom templates — use free-form replies inside the 24h window and Twilio's pre-approved sample templates for business-initiated messages._
Core flows only:
- **Source-tracked entry:** parse `[ref:qr-reception]` / `[ref:web-booking]` tokens from the first prefilled message; store first-touch `source`/`campaign`; strip the token from what's shown.
- **Menu-first navigation** (interactive list) + free-text fallback to intent layer.
- **Appointment book / reschedule** with one-tap slot buttons.
- **Clinic timings / address / services** from a **hardcoded clinic profile** (never AI-generated).
- **Medicine reminders** from **structured receptionist entry** (no OCR yet).
- **Report-ready notification** (secure link, not content).
- **Prescription PDF delivery** (PDF must carry doctor reg. no., signature, patient details — Telemedicine Guidelines 2020).
- **Review flow** (<3★ → thanks; >3★ → Google link — note this is review-gating, a gray area).
- **Utility broadcast** (e.g. "clinic closed today") to opted-in patients.
- **Multilingual menu + canned responses** in EN / HI / Hinglish; store `preferred_language`.
- **Exit criteria:** a real end-to-end patient journey works against the Twilio sandbox with a few testers who've joined it — and the same flows run through the `MessagingChannel` interface (so nothing is hard-wired to Twilio).

### Phase 2 — Real-number pilot _(one friendly clinic, live)_
The sandbox can't go live (shared number, no custom templates). Move to a real dedicated number. **Decision point** (record in §7):
- **Option A — stay on Twilio:** register a **WhatsApp Sender** via Twilio's WhatsApp Self Sign-up (Console → Messaging → Senders → WhatsApp Senders). Still requires Meta Business verification (1–2 weeks) behind the scenes, but Twilio manages the plumbing. Faster, costs the $0.005/msg markup.
- **Option B — migrate to Meta Cloud API direct now:** do the Meta setup (§6, Track C). More setup work, no markup, and it's where v1 lands anyway. Because of the adapter, this is a config + adapter swap, not a rewrite.
- Either way: dedicated number (not personal, not on WhatsApp already), **business verification**, **display name approval**, **payment method**, **utility templates approved**.
- Run with real patients for 4–6 weeks. Measure no-show reduction, review growth, message costs.
- **Exit criteria:** the clinic would be unhappy to lose it. Real metrics in hand.

### Phase 3 — v1 hardening & multi-tenant
- **Tech Provider status + Embedded Signup** so onboarding clinic #2…#N is a signup flow, not an engineering task.
- **Clinic dashboard** (profile, patients, reminders, broadcasts, analytics).
- **EMR/HMIS integration** so report-ready and reminders fire automatically.
- **Marketing broadcasts** with proper marketing opt-in + quality-rating monitoring (respect the ~2 marketing msgs/user/day cap).
- **Full multilingual pipeline:** detect language → translate intent to English for NLU → reply → translate back, with care around medical terms.
- **Exit criteria:** a new clinic can self-onboard and run without you touching code.

### Phase 4 — Differentiators _(the moat)_
- **Doctor-reviewed AI report summaries** — generated, shown **inside the authenticated portal**, reviewed/approved by the doctor before the patient sees them, labelled "not medical advice."
- **Prescription OCR** as *drafts* the receptionist confirms (never auto-scheduled).
- **AI triage** ("is this normal after surgery?") that routes anything non-trivial to a human/on-call doctor — never diagnoses.

---

## 5. What to maintain (the "living document" set)

Keep these under a `docs/` folder in the repo. This file is the index; the others go deeper.

- **`BUILD_SESSIONS.md`** — the session-by-session execution brief handed to the coding agent (Fable 5). Turns this plan into concrete, dependency-ordered build tasks with acceptance criteria. Keep its status table current as sessions complete.
- **`PRD.md`** — product requirements, user stories, scope per phase.
- **`architecture.md`** — system diagram, data model, tenant isolation approach.
- **`template-registry.md`** — every WhatsApp template: name, category (utility/marketing/auth), language variants, approval status, the exact copy.
- **`compliance.md`** — consent model, DPA status per clinic, sub-processor list, data-retention schedule, opt-out handling, breach-response runbook.
- **`decisions/` (ADRs)** — one short file per significant decision (e.g. "chose NestJS over FastAPI", "review-gating accepted with caveats"). Date + reasoning + alternatives.
- **`runbook.md`** — how to deploy, rotate the Meta token, add a clinic, respond to an incident.
- **`CHANGELOG.md`** — what shipped when.

Rule of thumb: **if a future-you would ask "why did we do it this way?", write an ADR now.**

---

## 6. Getting a number — Twilio for POC, Meta as the upgrade path

Three tracks. **Track A** = build the POC on Twilio (do this now). **Track B** = take Twilio live for the pilot. **Track C** = the Meta Cloud API path we migrate to for v1 (kept here so we don't lose the knowledge).

### Track A — Twilio Sandbox (POC, minutes to first message)

1. **Sign up at twilio.com.** You get trial credit (~$15) and trial accounts include ~100 free WhatsApp messages. No WABA and no sender registration needed for the sandbox.
2. **Activate the sandbox:** Console → Messaging → **Try it out → Send a WhatsApp message**. Accept terms and confirm. Twilio gives you the shared sandbox number **+1 415 523 8886** and a **join keyword** (e.g. `join sunny-cat`).
3. **Join from your test phones:** each tester sends `join <your-keyword>` to +14155238886 on WhatsApp (or scans the QR). Twilio confirms they've joined. You can **only** message people who've joined — messaging anyone else fails with **Error 63015**.
4. **Get your credentials:** copy your **Account SID** and **Auth Token** from the Console; set them as `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` in your secrets/env.
5. **Point the inbound webhook at your app:** Sandbox settings → **Sandbox Configuration** → set **"When a message comes in"** to your HTTPS endpoint (use **ngrok** for local dev). Optionally set the **Status callback URL** to receive `queued/sent/delivered/read/failed` updates.
6. **Send / reply:** inbound webhooks arrive in the same shape as SMS — `From` and `To` are `whatsapp:+E164`, `Body` holds the text, `MediaUrl0` holds media (images JPG/PNG, audio, PDF, up to 16 MB). Reply with **TwiML** or the **Programmable Messaging REST API**. Free-form replies work inside the 24-hour service window; for business-initiated messages the sandbox only allows **Twilio's pre-approved sample templates** (e.g. the Appointment Reminder template) — you **cannot** use custom templates until Track B.

**Sandbox limits to design around:** shared Twilio-branded number; **session expires 3 days** after each join (testers must rejoin); **1 message / 3 seconds**; no custom templates; occasional country restrictions.

Everything you build here goes through the `MessagingChannel` interface via `TwilioChannel`, so none of it is throwaway.

### Track B — Twilio registered sender (live pilot, Phase 2 Option A)

1. **Get a dedicated number** the clinic owns that is **not already on WhatsApp** (fresh SIM or unused line that can receive a call/SMS code). If it's on WhatsApp, remove it there first.
2. Console → Messaging → **Senders → WhatsApp Senders** → register a sender via **WhatsApp Self Sign-up** (direct customers). This runs Meta Business verification + display-name approval behind the scenes (allow **1–2 weeks**).
3. **Configure the sender's endpoint:** attach it to a **Messaging Service** or set an **individual webhook URL** for inbound + status callbacks.
4. **Create and submit your custom templates** (utility category) for approval.
5. Go live. Twilio's per-message markup applies (see §8).

### Track C — Meta Cloud API direct (v1 target / Phase 2 Option B)

_Kept for the migration. Swapping to this = new adapter (`MetaCloudChannel`) + config, because business logic already sits behind the interface._

1. **Meta developer account** at developers.facebook.com.
2. **Create a business app:** My Apps → Create App → **Other → Business**.
3. **Add the WhatsApp product** → **Set up**. This auto-creates a **test WABA** and a **free test number** (a second free way to prototype if ever needed).
4. **WhatsApp → API Setup:** save the **phone number ID**, **WABA ID**, and temporary **access token**. Add up to **5** test recipients (verify each with the code). Send `hello_world` to confirm.
5. **Webhook:** WhatsApp → Configuration → Edit → enter **Callback URL** + a **Verify Token you invent** → Verify & Save → subscribe to the **`messages`** field.
6. **Permanent token:** Business Settings → **System Users** → add Admin system user → Generate token → your app, expiration **Never**, permissions **`whatsapp_business_messaging`** + **`whatsapp_business_management`** → store in secrets. (API-Setup token expires ~24h.)
7. **For a real number:** add a dedicated number, complete **Business Verification**, get **display name approved**, add a **payment method**, register the number (status must show **connected**), get utility templates approved. Current Graph API version is **v23.0** (check dashboard).
8. **Multi-tenant later:** register as a **Tech Provider** and use **Embedded Signup** so each clinic connects its own number through a signup flow.

> **Number strategy reminder (all tracks):** one dedicated number per clinic; on Meta a new business portfolio is capped at 2 numbers, auto-raised to 20 after verification or a 2,000 messaging limit. Never use separate numbers to tell QR vs website apart — use `[ref:…]` tokens (see Phase 1).

---

## 7. Decision log (fill this in as you go)

| Date | Decision | Reason | Alternatives considered |
|---|---|---|---|
| _[date]_ | **Twilio for POC, Meta Cloud API direct for v1** | Twilio = minutes to first message, no Meta verification to prototype; Meta direct = cheaper at scale (no $0.005 markup) | Meta test number for POC; BSP (AiSensy/Wati/Gupshup) |
| _[date]_ | **Provider-agnostic `MessagingChannel` adapter from day one** | Makes the Twilio→Meta migration a config/adapter swap, not a rewrite | Hard-wiring Twilio (rejected — lock-in) |
| _[date]_ | _[Phase 2: Twilio registered sender (A) vs Meta direct (B)]_ | | |
| _[date]_ | **Backend: Python + FastAPI** | Fastest to build with an AI coding agent; native LLM-layer fit; async support | NestJS/TypeScript |
| _[date]_ | **Job queue: Celery+Redis (or APScheduler for POC)** | Python-native; BullMQ was Node-only and no longer fits | BullMQ (dropped), Temporal (later) |
| _[date]_ | **Walking skeleton built:** `MessagingChannel`/`TwilioChannel`/factory + `/webhook/twilio` echo route, tested | Proves the adapter boundary before any feature work | — |

---

## 8. Cost notes (India)

- **POC (Twilio sandbox):** effectively free within the ~100-message trial allotment (~$15 credit); after that, standard Twilio rates apply even in the sandbox. Negligible at POC volume.
- **Twilio markup — the gotcha:** Twilio adds **~$0.005 per message on *both* inbound and outbound**, on top of Meta's per-message fee, and **$0.001 per failed message**. Crucially, Twilio's $0.005 applies **even to messages that are free on Meta's side** (service-window replies). So the "free 24h window" is free on Meta but still costs $0.005/msg on Twilio. India Meta utility fee is cheap (~$0.0034), so per message you're roughly at Twilio's markup plus that.
- **This is the main reason v1 migrates to Meta Cloud API direct** — at scale the $0.005×(in+out) markup dominates the bill. For a single pilot clinic it's immaterial; for hundreds of clinics it's the difference-maker.
- **Design for free windows regardless:** keep flows conversational so patients keep replying (put QR codes everywhere, "message us to book" links) — this minimises paid business-initiated templates on either provider.
- **Meta-direct reference:** a single-clinic BSP-managed deployment in India runs ₹5,000–₹25,000/month; going Cloud-API-direct removes both the BSP layer and the Twilio markup.

---

## 9. Open questions to resolve

- Phase 2 go-live: register a Twilio sender (fast) or migrate to Meta Cloud API direct (cheaper, where v1 lands anyway)?
- Data residency vs Twilio: Twilio processes on US servers — check this against the clinic DPA before going live on Twilio for real patient data (Meta Cloud API in `ap-south-1` is cleaner for DPDP residency).
- Hosting for POC: Render/Railway (fast) vs AWS Fargate (residency-clean) from day one?
- Which LLM provider, and is its data-processing acceptable under the clinic DPA?
- EMR/HMIS targets for Phase 3 integration (which systems do your first clinics use?)
- Review-gating: keep as-is (gray area) or switch to a compliant "ask everyone" variant?
