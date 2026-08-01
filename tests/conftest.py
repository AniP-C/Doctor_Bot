"""Shared fixtures: every test gets a fresh, fully-migrated SQLite database
(the same Alembic chain Postgres runs — RLS DDL is Postgres-gated inside the
migration). No services needed; see docs/architecture.md → "How it's tested".

Also home to the FakeChannel + inbound-message helpers used by the handler
tests — handlers only ever see the MessagingChannel interface.
"""
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.channels.base import InboundMessage, MessagingChannel, OutboundMessage
from app.repositories import clinics

REPO_ROOT = Path(__file__).resolve().parents[1]

CLINIC_NUMBER = "+14155238886"
PATIENT_PHONE = "+919812345678"


@pytest.fixture(autouse=True)
def fresh_inbound_guard():
    """Clear the inbound dedup window between tests.

    It's process-global (app/inbound_guard.py), and the webhook tests reuse
    fixed message ids like "wamid.IN1" — without this, the second test to use
    an id would have its message silently dropped as a duplicate.
    """
    from app.inbound_guard import reset_seen

    reset_seen()
    yield
    reset_seen()


@pytest.fixture(autouse=True)
def rules_only_intent(monkeypatch):
    """Unit tests never talk to Gemini: force the rules-only classifier even
    when the developer's .env carries a real GEMINI_API_KEY."""
    from app import intent
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_api_key", "")
    intent.get_intent_classifier.cache_clear()
    yield
    intent.get_intent_classifier.cache_clear()


class FakeChannel(MessagingChannel):
    name = "fake"

    def __init__(self, fail_sends: bool = False):
        self.sent: list[OutboundMessage] = []
        self.fail_sends = fail_sends

    def parse_inbound(self, payload: dict) -> InboundMessage:  # pragma: no cover
        raise NotImplementedError

    def send(self, message: OutboundMessage) -> str:
        if self.fail_sends:
            raise RuntimeError("simulated provider outage")
        self.sent.append(message)
        return f"FAKE{len(self.sent)}"


def make_inbound(
    text: str,
    *,
    sender: str = PATIENT_PHONE,
    recipient: str = CLINIC_NUMBER,
    message_id: str = "SM1",
    interactive_id: str | None = None,
) -> InboundMessage:
    return InboundMessage(
        channel="fake",
        sender=sender,
        text=text,
        message_id=message_id,
        recipient=recipient,
        interactive_id=interactive_id,
        raw={"Body": text},
    )


@pytest.fixture()
def clinic(session_factory):
    with session_factory() as session:
        created = clinics.create_clinic(
            session, name="Mehra Eye Clinic", whatsapp_number=CLINIC_NUMBER
        )
        session.commit()
    return created


def run_migrations(url: str) -> None:
    cfg = Config()
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")


@pytest.fixture()
def sqlite_url(tmp_path) -> str:
    return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture()
def session_factory(sqlite_url):
    run_migrations(sqlite_url)
    engine = create_engine(sqlite_url)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()
