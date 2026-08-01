"""Application settings, loaded from environment / .env.

Everything provider-specific is keyed by CHANNEL_PROVIDER so the adapter
factory can pick the right implementation. Today: twilio. Later: meta.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Which channel adapter to use: "twilio" (POC) or "meta" (WhatsApp Cloud API).
    channel_provider: str = "meta"

    # --- Twilio (POC) ---
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    # Sandbox default. Replace with your registered sender for the live pilot.
    twilio_whatsapp_from: str = "whatsapp:+14155238886"

    # --- Meta WhatsApp Cloud API (v1) ---
    # Permanent (system-user) access token from the Meta App dashboard.
    meta_access_token: str = ""
    # The sender's Phone Number ID (NOT the display number) — Graph path segment.
    meta_phone_number_id: str = ""
    # Your own secret, echoed back during GET webhook verification. Pick any
    # long random string and enter the SAME value in the Meta webhook config.
    meta_verify_token: str = ""
    # App Secret (App dashboard → Settings → Basic). Signs inbound webhooks;
    # keep set in production so signature validation can fail closed.
    meta_app_secret: str = ""
    # Graph API version for the messages endpoint.
    meta_api_version: str = "v21.0"
    # Verify the X-Hub-Signature-256 on inbound Meta webhooks. Keep ON in prod.
    validate_meta_signature: bool = True

    # Send tappable WhatsApp list/button menus (Session 9). Typed numbers
    # always work; flip this off to force plain numbered text everywhere.
    interactive_buttons: bool = True

    # Verify inbound webhooks are genuinely from Twilio. Keep ON in production.
    validate_twilio_signature: bool = True
    # The public URL Twilio calls (e.g. your ngrok https URL, no trailing path).
    # Needed so signature validation uses the exact URL Twilio signed.
    public_base_url: str = ""

    # --- Persistence (Session 1; simplified Session 9) ---
    # ADR: SQLite file DB. At the target scale (tens of clinics, one worker)
    # it's plenty, and there is nothing to install or keep running. Postgres
    # remains a straight swap via DATABASE_URL if that ever changes.
    database_url: str = "sqlite:///./clinic_bot.db"

    # --- Conversation state (Session 3; in-memory only since Session 9) ---
    # Abandoned conversations expire after this long.
    conversation_ttl_hours: int = 48

    # --- Inbound delivery guard (app/inbound_guard.py) ---
    # Ignore an inbound message this many minutes after the patient SENT it.
    # Meta queues webhooks it can't deliver (server down, stale tunnel URL) and
    # replays the backlog on reconnect — without this the bot answers a pile of
    # long-abandoned messages at once, which reads as unprompted messaging.
    # 0 disables the check (process everything, however old).
    inbound_max_age_minutes: int = 10

    # --- Reminder engine (Session 7) ---
    # ADR: APScheduler in-process, not Celery+Redis — single-worker POC on a
    # machine without Redis/Docker. Upgrade trigger: multiple workers/many
    # clinics → Celery, reusing send_due_reminders() as the task body.
    scheduler_enabled: bool = True
    reminder_poll_seconds: int = 60
    appointment_reminder_lead_hours: int = 24

    # --- Intent LLM fallback (Session 9) ---
    # Empty key = rules-only classification (exactly the old behavior).
    # With a key, free text the rules can't match is classified by Gemini
    # into the same closed Intent set — label-picking only, never reply text.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    # Hard cap per call; on timeout the message just takes the unmatched path.
    intent_llm_timeout_seconds: float = 4.0

    # --- Internal staff API (Session 8+) ---
    # Shared bearer token for receptionist/operator endpoints. Empty =
    # endpoints disabled (503, fail closed). Real staff auth: Phase 3.
    internal_api_token: str = ""
    # Open-ended regimens pre-generate this many days of reminders.
    medicine_reminder_horizon_days: int = 30

    # --- Medicine adherence (Session 9; one-tap buttons on the dose) ---
    # Each medicine dose reminder carries ✅ Taken / Skipped buttons and opens an
    # adherence check-in for that dose. Off → no adherence tracking.
    adherence_checkins_enabled: bool = True
    # A patient tap/reply within this window (from dose delivery) counts as a
    # response; after it, the dose is logged no_response.
    adherence_response_window_hours: int = 6

    # --- Report delivery via WhatsApp template (24h-window-closed pass) ---
    # Must already exist and be APPROVED as a Utility template in the Meta
    # Business Manager under this exact name, with a quick-reply button whose
    # payload matches REPORT_BUTTON_PAYLOAD in app/handlers/router.py
    # ("SEND_REPORT_HERE"). This app sends the template; it cannot create or
    # approve it.
    report_template_name: str = "portal_report_alert"
    report_template_language: str = "en_US"

    # --- Two-step Google Review flow ---
    # Hours after "Mark visited" before the review ask fires.
    review_request_delay_hours: int = 3


settings = Settings()
