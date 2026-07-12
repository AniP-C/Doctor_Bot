"""Shared fixtures: every test gets a fresh, fully-migrated SQLite database
(the same Alembic chain Postgres runs — RLS DDL is Postgres-gated inside the
migration). No services needed; see docs/architecture.md → "How it's tested".
"""
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

REPO_ROOT = Path(__file__).resolve().parents[1]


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
