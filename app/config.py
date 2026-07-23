"""Application settings, loaded from environment / .env.

Everything provider-specific is keyed by CHANNEL_PROVIDER so the adapter
factory can pick the right implementation. Today: twilio. Later: meta.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Which channel adapter to use: "twilio" now, "meta" for v1.
    channel_provider: str = "twilio"

    # --- Twilio (POC) ---
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    # Sandbox default. Replace with your registered sender for the live pilot.
    twilio_whatsapp_from: str = "whatsapp:+14155238886"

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

    # --- Medicine adherence check-ins (Session 9) ---
    # After each medicine reminder is sent, a short "did you take it?" follow-up
    # goes out this many minutes later. Off → no check-ins scheduled.
    adherence_checkins_enabled: bool = True
    adherence_checkin_delay_minutes: int = 45
    # A patient reply within this window (from when the check-in was sent)
    # counts as confirmation; after it, the check-in is logged no_response.
    adherence_response_window_hours: int = 6


settings = Settings()
