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

    # Verify inbound webhooks are genuinely from Twilio. Keep ON in production.
    validate_twilio_signature: bool = True
    # The public URL Twilio calls (e.g. your ngrok https URL, no trailing path).
    # Needed so signature validation uses the exact URL Twilio signed.
    public_base_url: str = ""

    # --- Persistence (Session 1) ---
    # Defaults match docker-compose.yml for local dev. Real deployments set
    # DATABASE_URL/REDIS_URL from a secrets manager, never from the repo.
    database_url: str = "postgresql+psycopg://clinic:clinic@localhost:5432/clinic_bot"
    redis_url: str = "redis://localhost:6379/0"

    # --- Conversation state (Session 3) ---
    # "redis" (default; multi-worker safe) or "memory" (single process only —
    # dev machines without Redis, and unit tests).
    conversation_store: str = "redis"
    # Abandoned conversations expire after this long.
    conversation_ttl_hours: int = 48

    # --- Reminder engine (Session 7) ---
    # ADR: APScheduler in-process, not Celery+Redis — single-worker POC on a
    # machine without Redis/Docker. Upgrade trigger: multiple workers/many
    # clinics → Celery, reusing send_due_reminders() as the task body.
    scheduler_enabled: bool = True
    reminder_poll_seconds: int = 60
    appointment_reminder_lead_hours: int = 24

    # --- Internal staff API (Session 8+) ---
    # Shared bearer token for receptionist/operator endpoints. Empty =
    # endpoints disabled (503, fail closed). Real staff auth: Phase 3.
    internal_api_token: str = ""
    # Open-ended regimens pre-generate this many days of reminders.
    medicine_reminder_horizon_days: int = 30


settings = Settings()
