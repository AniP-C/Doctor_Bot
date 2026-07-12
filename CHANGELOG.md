# Changelog

One line per completed build session (see docs/BUILD_SESSIONS.md §4 for the
detailed session log).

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
